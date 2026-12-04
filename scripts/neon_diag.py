"""Neon implicit-cache diagnostic. NOT part of the experiment design.

Sends a ~10K token prefix to gemini-4-neon in several request shapes to find out which, if any,
produce cache hits. Hard spend stop (default $1). Reads GEMINI_API_KEY from the environment only
and never prints it. Rates come from config/prices.yaml.

Usage: python scripts/neon_diag.py [--stop-usd 1.0] [--chars 41000]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml
from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
MODEL = "gemini-4-neon"
M = 1_000_000


class Budget:
    def __init__(self, stop_usd: float, rate_in: float, rate_read: float, rate_out: float, worst_call: float):
        self.stop, self.spent = stop_usd, 0.0
        self.rate_in, self.rate_read, self.rate_out, self.worst_call = rate_in, rate_read, rate_out, worst_call

    def can_call(self) -> bool:
        return self.spent + self.worst_call <= self.stop

    def add(self, total_in: int, cached: int, out_billed: int) -> float:
        c = ((total_in - cached) * self.rate_in + cached * self.rate_read + out_billed * self.rate_out) / M
        self.spent += c
        return c


def g(obj, name, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stop-usd", type=float, default=1.0)
    ap.add_argument("--chars", type=int, default=41000)
    args = ap.parse_args()

    prices = yaml.safe_load((ROOT / "config" / "prices.yaml").read_text())
    p = prices["models"]["neon"] if "models" in prices else prices["neon"]
    body = (ROOT / "prefix" / "prefix_full.txt").read_text()[: args.chars]
    # worst case per call: 3 chars per token, all uncached, full 300 output tokens
    worst_call = ((args.chars + 200) / 3.0 * p["input"] + 300 * p["output"]) / M
    bud = Budget(args.stop_usd, p["input"], p["cache_read"], p["output"], worst_call)

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    out_dir = ROOT / "results" / "neon_diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"neon_diag_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"
    rows = []

    def prefix() -> str:
        return f"[trial-salt: {secrets.token_hex(6)}]\n{body}"

    gen_cfg = {"thinking_level": "low", "max_output_tokens": 300}
    questions = ["Reply with the single word OK.", "Reply with the single word DONE.",
                 "Reply with the single word YES.", "Reply with the single word FINE."]

    async def record(variant: str, idx: int, wait_s: float, coro_fn, usage_kind: str):
        if not bud.can_call():
            print(f"STOP: budget stop reached before {variant} call {idx} (spent ${bud.spent:.4f})")
            return None
        if wait_s:
            await asyncio.sleep(wait_s)
        t0 = time.time()
        row = {"variant": variant, "call": idx, "wait_before_s": wait_s,
               "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            resp = await coro_fn()
        except Exception as e:  # an error costs nothing; record it and move on
            row["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            print(f"{variant:<28} call {idx}  ERROR {row['error']}")
            rows.append(row)
            return None
        row["latency_s"] = round(time.time() - t0, 1)
        if usage_kind == "interactions":
            u = g(resp, "usage")
            total_in = int(g(u, "total_input_tokens", 0) or 0)
            cached = int(g(u, "total_cached_tokens", 0) or 0)
            out_b = int(g(u, "total_output_tokens", 0) or 0) + int(g(u, "total_thought_tokens", 0) or 0)
        else:
            u = g(resp, "usage_metadata")
            total_in = int(g(u, "prompt_token_count", 0) or 0)
            cached = int(g(u, "cached_content_token_count", 0) or 0)
            out_b = int(g(u, "candidates_token_count", 0) or 0) + int(g(u, "thoughts_token_count", 0) or 0)
        try:
            row["raw_usage"] = json.loads(u.model_dump_json(exclude_none=True)) if hasattr(u, "model_dump_json") else u
        except Exception:
            row["raw_usage"] = str(u)
        row.update(total_input=total_in, cached=cached, output_billed=out_b)
        row["cost_usd"] = round(bud.add(total_in, cached, out_b), 5)
        rows.append(row)
        print(f"{variant:<28} call {idx}  wait {wait_s:>4.0f}s  input {total_in:>6}  cached {cached:>6}  "
              f"out {out_b:>3}  ${row['cost_usd']:.4f}  {row['latency_s']}s")
        return resp

    waits = [0, 0, 10, 30]

    # A. Same shape as the experiment: prefix in system_instruction, store=False. Four sightings.
    pa = prefix()
    for i in range(4):
        await record("A sys_instr store=False", i + 1, waits[i], lambda i=i: client.aio.interactions.create(
            model=MODEL, system_instruction=pa, input=questions[i], generation_config=gen_cfg, store=False), "interactions")

    # B. Prefix inside `input` (no system_instruction), store=False.
    pb = prefix()
    for i in range(4):
        await record("B prefix in input", i + 1, waits[i], lambda i=i: client.aio.interactions.create(
            model=MODEL, input=pb + "\n\n" + questions[i], generation_config=gen_cfg, store=False), "interactions")

    # C. system_instruction, store=True, independent requests.
    pc = prefix()
    for i in range(4):
        await record("C sys_instr store=True", i + 1, waits[i], lambda i=i: client.aio.interactions.create(
            model=MODEL, system_instruction=pc, input=questions[i], generation_config=gen_cfg, store=True), "interactions")

    # D. Stateful conversation: store=True and previous_interaction_id.
    pd = prefix()
    prev = None
    for i in range(3):
        def call(i=i, prev_id=prev):
            kw = dict(model=MODEL, system_instruction=pd, input=questions[i], generation_config=gen_cfg, store=True)
            if prev_id:
                kw["previous_interaction_id"] = prev_id
            return client.aio.interactions.create(**kw)
        resp = await record("D stateful previous_id", i + 1, waits[i], call, "interactions")
        prev = g(resp, "id") if resp is not None else prev

    # E. Byte-identical request repeated (same question), store=False.
    pe = prefix()
    for i in range(3):
        await record("E identical request", i + 1, waits[i], lambda: client.aio.interactions.create(
            model=MODEL, system_instruction=pe, input=questions[0], generation_config=gen_cfg, store=False), "interactions")

    # F. Older generateContent API instead of Interactions.
    pf = prefix()
    try:
        cfg = types.GenerateContentConfig(system_instruction=pf, max_output_tokens=300,
                                          thinking_config=types.ThinkingConfig(thinking_level="low"))
    except Exception as e:
        cfg = None
        print(f"F generateContent: could not build config ({type(e).__name__}: {e})")
    if cfg is not None:
        for i in range(4):
            await record("F generateContent", i + 1, waits[i], lambda i=i: client.aio.models.generate_content(
                model=MODEL, contents=questions[i], config=cfg), "generate_content")

    with out_path.open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    hits = sum(1 for r in rows if r.get("cached", 0) > 0)
    print(f"\ncalls={len(rows)} errors={sum(1 for r in rows if 'error' in r)} calls_with_cached_tokens={hits} "
          f"spent=${bud.spent:.4f} (stop ${bud.stop:.2f})\nsaved {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
