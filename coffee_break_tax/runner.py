"""Run trials in parallel with asyncio.

One trial = call 1 (writes the cache), optional keep-alive pings, a sleep for the gap, then call 2
(same prefix, different trivial question). Every call becomes one row in the results DB.
"""
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from .budget import Budget, BudgetExceeded
from .clock import Clock
from .config import Config
from .db import ResultsDB
from .planner import Trial, worst_call_cost
from .pricing import Pricer
from .providers.base import Provider, redact
from .schema import CallRequest


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class RunContext:
    cfg: Config
    run_id: str
    db: ResultsDB
    clock: Clock
    pricer: Pricer
    budget: Budget
    providers: dict[str, Provider]
    prefix_body: str
    prefix_sha256: str
    is_mock: bool
    prefix_tokens_worst: float
    log: Callable[[str], None] = field(default=lambda s: print(s, file=sys.stderr, flush=True))
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    sems: dict = field(default_factory=dict)
    stats: dict = field(default_factory=lambda: {"calls": 0, "errors": 0, "trials_complete": 0, "trials_failed": 0,
                                                 "trials_aborted": 0, "warnings": 0})

    def sem(self, model: str) -> asyncio.Semaphore:
        if model not in self.sems:
            self.sems[model] = asyncio.Semaphore(int(self.cfg.models[model].get("max_concurrency", 8)))
        return self.sems[model]


async def _do_call(ctx: RunContext, t: Trial, kind: str, call_index: int, question: str,
                   actual_gap_s: float | None = None) -> bool:
    """Send one call and store one DB row. Returns True on success. Raises BudgetExceeded to abort."""
    provider = ctx.providers[t.model]
    v_for_cost = "default" if t.variant == "keepalive" else t.variant
    worst = worst_call_cost(ctx.cfg, t.model, v_for_cost, ctx.prefix_tokens_worst)
    reserved = ctx.budget.reserve(worst)  # raises BudgetExceeded BEFORE anything is sent
    req = CallRequest(kind=kind, salt=t.salt, prefix_body=ctx.prefix_body, question=question, variant=t.variant)
    started = utc_now()
    row = {
        "run_id": ctx.run_id, "trial_id": t.trial_id, "model": t.model, "model_id": provider.model_id,
        "variant": t.variant, "gap_minutes": t.gap_minutes, "repeat_index": t.repeat_index,
        "call_kind": kind, "call_index": call_index, "started_at": started, "actual_gap_seconds": actual_gap_s,
        "price_snapshot_date": ctx.pricer.as_of, "prefix_sha256": ctx.prefix_sha256, "salt": t.salt,
        "is_mock": int(ctx.is_mock),
    }
    try:
        async with ctx.sem(t.model):
            result = await provider.call(req)
    except Exception as exc:  # noqa: BLE001 - record and continue; one failed call must not kill the run
        ctx.budget.settle(reserved, 0.0)
        row.update(error=redact(f"{type(exc).__name__}: {exc}")[:500], cost_usd=0.0)
        ctx.db.insert("calls", row)
        ctx.stats["errors"] += 1
        ctx.log(f"  ERROR {t.model} {t.variant} gap={t.gap_minutes:g} r{t.repeat_index} {kind}: {row['error']}")
        return False
    u = result.usage
    cost = ctx.pricer.cost(t.model, u).total
    row.update(
        cache_write_tokens=u.cache_write_tokens, cache_write_short_tokens=u.cache_write_short,
        cache_write_long_tokens=u.cache_write_long, cache_read_tokens=u.cache_read_tokens,
        uncached_input_tokens=u.uncached_input_tokens, output_tokens=u.output_tokens,
        thinking_tokens=u.thinking_tokens, hit=int(u.hit), cost_usd=cost, latency_s=result.latency_s,
        request_settings_json=json.dumps(result.request_settings, sort_keys=True, default=str),
        raw_usage_json=u.raw_usage_json, warnings="; ".join(u.warnings) or None,
    )
    ctx.db.insert("calls", row)  # store first, then enforce the cap
    ctx.stats["calls"] += 1
    if u.warnings:
        ctx.stats["warnings"] += 1
        ctx.log(f"  WARN {t.model} {kind}: {'; '.join(u.warnings)}")
    ctx.budget.settle(reserved, cost)  # may raise BudgetExceeded if actual spend passed the cap
    return True


async def _wait_until(ctx: RunContext, t: float) -> None:
    """Sleep until experiment time t, but wake every 30 s so a budget stop is noticed quickly."""
    while True:
        remaining = t - ctx.clock.now()
        if remaining <= 0:
            return
        if ctx.stop.is_set():
            raise BudgetExceeded("run stopped")
        await ctx.clock.sleep(min(remaining, 30.0))


async def run_trial(ctx: RunContext, t: Trial, launch_at: float) -> None:
    mcfg = ctx.cfg.models[t.model]
    q = ctx.cfg.experiment["questions"]
    status = "complete"
    try:
        await _wait_until(ctx, launch_at)
        if ctx.stop.is_set():
            raise BudgetExceeded("run stopped before this trial started")
        if not await _do_call(ctx, t, "write", 1, q["call1"]):
            status = "failed"
        else:
            last = ctx.clock.now()
            call1_end = last
            interval_s = t.ping_interval_s or mcfg["keepalive"]["interval_minutes"] * 60
            gap_s = t.gap_minutes * 60
            k = 0
            if t.variant == "keepalive":
                while last + interval_s < call1_end + gap_s - 30:
                    await _wait_until(ctx, last + interval_s)
                    if ctx.stop.is_set():
                        raise BudgetExceeded("run stopped")
                    k += 1
                    await _do_call(ctx, t, "ping", 2 + k, q["ping"])
                    last = ctx.clock.now()
            await _wait_until(ctx, call1_end + gap_s)
            if ctx.stop.is_set():
                raise BudgetExceeded("run stopped")
            actual_gap = ctx.clock.now() - call1_end
            if not await _do_call(ctx, t, "test", 2, q["call2"], actual_gap_s=actual_gap):
                status = "failed"
    except BudgetExceeded as exc:
        status = "aborted_budget"
        ctx.stop.set()
        ctx.log(f"  STOP: {exc}")
    finally:
        ctx.db.insert("trials", {"trial_id": t.trial_id, "run_id": ctx.run_id, "model": t.model, "variant": t.variant,
                                 "gap_minutes": t.gap_minutes, "repeat_index": t.repeat_index, "salt": t.salt,
                                 "status": status})
        key = {"complete": "trials_complete", "failed": "trials_failed", "aborted_budget": "trials_aborted"}[status]
        ctx.stats[key] += 1


async def run_all(ctx: RunContext, trials: list[Trial]) -> None:
    """Launch all trials. Within each model, launches are staggered to stay under rate limits."""
    per_model: dict[str, int] = {}
    tasks = []
    start = ctx.clock.now()
    for t in trials:  # already sorted: longest gaps first
        i = per_model.get(t.model, 0)
        per_model[t.model] = i + 1
        launch_at = start + i * float(ctx.cfg.models[t.model].get("stagger_seconds", 2))
        tasks.append(asyncio.create_task(run_trial(ctx, t, launch_at)))
    await asyncio.gather(*tasks)
