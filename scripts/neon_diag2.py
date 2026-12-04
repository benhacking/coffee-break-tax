"""Neon implicit-cache confirmation round. NOT part of the experiment design.

Three tests on gemini-4-neon with a ~10K token prefix (fresh salt per trial):
  A_delay : the experiment's shape (system_instruction, store=False, different question on call 2),
            call 2 sent 20 seconds after call 1 finishes. 5 trials.
  E_x5    : byte-identical request sent 5 times in a row. 2 prefixes.
  D_gap   : stateful conversation (store=True, previous_interaction_id), call 2 after 0, 2 and 6 minutes.
            3 repeats per gap.
Hard spend stop (default $1.50). Reads GEMINI_API_KEY from the environment only, never prints it.
Rates come from config/prices.yaml.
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

ROOT = Path(__file__).resolve().parent.parent
MODEL = "gemini-4-neon"
M = 1_000_000
GEN = {"thinking_level": "low", "max_output_tokens": 300}
Q1 = "Reply with the single word OK."
Q2 = "Reply with the single word DONE."


def g(obj, name, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stop-usd", type=float, default=1.5)
    ap.add_argument("--chars", type=int, default=41000)
    ap.add_argument("--sequential", action="store_true", help="one request in flight at a time")
    ap.add_argument("--d-seconds", default="", help="comma list of pauses in seconds: run ONLY conversation-mode trials at these pauses, 3 repeats, one at a time")
    ap.add_argument("--timeout", type=float, default=120.0, help="seconds per call before giving up")
    ap.add_argument("--max-failures", type=int, default=3, help="abort after this many errors or timeouts")
    args = ap.parse_args()

    prices = yaml.safe_load((ROOT / "config" / "prices.yaml").read_text())
    p = prices["models"]["neon"] if "models" in prices else prices["neon"]
    body = (ROOT / "prefix" / "prefix_full.txt").read_text()[: args.chars]
    worst_call = ((args.chars + 10400) / 3.0 * p["input"] + 300 * p["output"]) / M
    state = {"spent": 0.0, "reserved": 0.0, "stopped": False, "failures": 0}
    out_dir = ROOT / "results" / "neon_diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"neon_diag2_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jsonl"

    def save(row: dict) -> None:
        rows.append(row)
        with out_path.open("a") as f:
            f.write(json.dumps(row) + "\n")
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    rows: list[dict] = []

    def prefix() -> str:
        return f"[trial-salt: {secrets.token_hex(6)}]\n{body}"

    async def call(test: str, trial: str, idx: int, gap_s, **kw):
        if state["failures"] >= args.max_failures:
            if not state["stopped"]:
                print(f"STOP: {state['failures']} failed or timed-out calls, aborting the round", flush=True)
            state["stopped"] = True
            return None
        if state["spent"] + state["reserved"] + worst_call > args.stop_usd:
            if not state["stopped"]:
                print(f"STOP: budget stop reached (spent ${state['spent']:.4f})")
            state["stopped"] = True
            return None
        state["reserved"] += worst_call
        row = {"test": test, "trial": trial, "call": idx, "gap_s": gap_s,
               "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        t0 = time.time()
        try:
            resp = await asyncio.wait_for(
                client.aio.interactions.create(model=MODEL, generation_config=GEN, **kw), timeout=args.timeout)
        except Exception as e:
            state["failures"] += 1
            if isinstance(e, asyncio.TimeoutError):
                # a timed-out request may still be billed: keep its worst-case reservation as spent
                state["spent"] += worst_call
                row["error"] = f"timeout after {args.timeout:.0f}s (counted as worst-case ${worst_call:.4f})"
            else:
                row["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            state["reserved"] -= worst_call
            save(row)
            print(f"{test:<8} {trial:<10} call {idx}  ERROR {row['error']}", flush=True)
            return None
        state["reserved"] -= worst_call
        u = g(resp, "usage")
        tin = int(g(u, "total_input_tokens", 0) or 0)
        cached = int(g(u, "total_cached_tokens", 0) or 0)
        outb = int(g(u, "total_output_tokens", 0) or 0) + int(g(u, "total_thought_tokens", 0) or 0)
        cost = ((tin - cached) * p["input"] + cached * p["cache_read"] + outb * p["output"]) / M
        state["spent"] += cost
        try:
            row["raw_usage"] = json.loads(u.model_dump_json(exclude_none=True))
        except Exception:
            row["raw_usage"] = str(u)
        row.update(total_input=tin, cached=cached, output_billed=outb, cost_usd=round(cost, 5),
                   latency_s=round(time.time() - t0, 1))
        save(row)
        gs = "" if gap_s is None else f"gap {gap_s:>5.0f}s"
        print(f"{test:<8} {trial:<10} call {idx}  {gs:<10} input {tin:>6}  cached {cached:>6}  out {outb:>3}  "
              f"${cost:.4f}  {row['latency_s']}s", flush=True)
        return resp

    async def a_delay(n: int):
        pre = prefix()
        await call("A_delay", f"a{n}", 1, None, system_instruction=pre, input=Q1, store=False)
        await asyncio.sleep(20)
        await call("A_delay", f"a{n}", 2, 20, system_instruction=pre, input=Q2, store=False)

    async def e_x5(n: int):
        pre = prefix()
        last = None
        for i in range(5):
            gap = None if last is None else time.time() - last
            await call("E_x5", f"e{n}", i + 1, gap, system_instruction=pre, input=Q1, store=False)
            last = time.time()

    async def d_gap(minutes: int, rep: int, start_delay: float):
        await asyncio.sleep(start_delay)
        pre = prefix()
        r1 = await call("D_gap", f"d{minutes}m_r{rep}", 1, None, system_instruction=pre, input=Q1, store=True)
        if r1 is None:
            return
        t_end = time.time()
        await asyncio.sleep(minutes * 60)
        await call("D_gap", f"d{minutes}m_r{rep}", 2, time.time() - t_end,
                   system_instruction=pre, input=Q2, store=True, previous_interaction_id=g(r1, "id"))

    full_text = (ROOT / "prefix" / "prefix_full.txt").read_text()
    tail_x, tail_y = full_text[60000:70000], full_text[80000:90000]   # ~2,500 tokens each, different text

    async def g_tail(n: int):
        """Shared prefix, then a LONG different tail (over 2,050 tokens) in the input."""
        pre = prefix()
        await call("G_tail", f"g{n}", 1, None, system_instruction=pre, input=tail_x + "\n\n" + Q1, store=False)
        await asyncio.sleep(5)
        await call("G_tail", f"g{n}", 2, 5, system_instruction=pre, input=tail_y + "\n\n" + Q2, store=False)

    async def run_sequential():
        for n in range(1, 4):
            await a_delay(n)
        for n in range(1, 3):
            await e_x5(n)
        for n in range(1, 4):
            await g_tail(n)
        for minutes in (0, 2, 6):
            for rep_i in (1, 2, 3):
                await d_gap(minutes, rep_i, start_delay=0)

    async def sequential_short_tests():
        for n in range(1, 6):
            await a_delay(n)
        for n in range(1, 3):
            await e_x5(n)

    tasks = [sequential_short_tests()]
    k = 0
    for minutes in (6, 2, 0):
        for rep in (1, 2, 3):
            tasks.append(d_gap(minutes, rep, start_delay=20.0 * k))
            k += 1
    probe = await call("probe", "p1", 1, None, system_instruction=prefix(), input=Q1, store=False)
    if probe is None or rows[-1].get("latency_s", 999) > 60:
        print("STOP: probe call failed or took over 60s, Neon is still too slow. Nothing else sent.", flush=True)
        return
    if args.d_seconds:
        secs = [float(x) for x in args.d_seconds.split(",")]
        for rep_i in (1, 2, 3):
            for sec in secs:
                await d_gap(sec / 60.0, rep_i, start_delay=0)
        print("\nConversation mode, call 2 hits by pause")
        for sec in secs:
            sel = [r for r in rows if r["test"] == "D_gap" and r["call"] == 2 and "error" not in r
                   and r["trial"].startswith(f"d{sec / 60.0}m_")]
            gaps = ", ".join(f"{r['gap_s']:.0f}s" for r in sel)
            print(f"  {sec:>4.0f}s pause: {sum(1 for r in sel if r['cached'] > 0)} of {len(sel)}   (actual gaps: {gaps})")
        print(f"calls={len(rows)} errors={sum(1 for r in rows if 'error' in r)} spent=${state['spent']:.4f} (stop ${args.stop_usd:.2f})\nsaved {out_path}")
        return
    if args.sequential:
        await run_sequential()
    else:
        await asyncio.gather(*tasks)

    def tally(test: str, pred) -> str:
        sel = [r for r in rows if r["test"] == test and "error" not in r and pred(r)]
        return f"{sum(1 for r in sel if r['cached'] > 0)} of {len(sel)}"

    print("\nSummary (calls with cached tokens, counting only calls after the first in each trial)")
    print("  A_delay call 2 at 20s        :", tally("A_delay", lambda r: r["call"] == 2))
    print("  E_x5 calls 2 to 5            :", tally("E_x5", lambda r: r["call"] > 1))
    print("  G_tail call 2 (long new tail):", tally("G_tail", lambda r: r["call"] == 2))
    for m in (0, 2, 6):
        print(f"  D_gap call 2 at {m} min        :", tally("D_gap", lambda r, m=m: r["call"] == 2 and r["trial"].startswith(f"d{m}m")))
    print(f"calls={len(rows)} errors={sum(1 for r in rows if 'error' in r)} spent=${state['spent']:.4f} "
          f"(stop ${args.stop_usd:.2f})\nsaved {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
