"""Command line entry point.

  python -m coffee_break_tax.run --plan                       # show the plan and cost estimate, no network
  python -m coffee_break_tax.run --dry-run                    # mock providers, no network, no cost
  python -m coffee_break_tax.run --tiny --budget-usd 2        # tiny prompt smoke test with real keys. RUN THIS FIRST
  python -m coffee_break_tax.run --budget-usd 80 --repeats 3  # the real experiment
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .budget import Budget
from .clock import Clock, VirtualClock
from .config import Config
from .db import ResultsDB
from .planner import Trial, make_trials, plan_costs
from .pricing import Pricer
from .providers import MissingKeyError, build_provider
from .providers.mock import build_mock_provider
from .runner import RunContext, run_all, utc_now


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="coffee_break_tax.run", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="mock providers on a virtual clock. No network, no cost")
    ap.add_argument("--tiny", action="store_true",
                    help="tiny prefix smoke test (needs keys and --budget-usd; add --dry-run to rehearse it on mocks)")
    ap.add_argument("--plan", action="store_true", help="print the plan and cost estimate, then exit")
    ap.add_argument("--budget-usd", type=float, default=None, help="hard cap. Required for real runs. Aborts before overspending")
    ap.add_argument("--allow-partial", action="store_true", help="start even if the worst-case cost is above the cap (trials may be cut short)")
    ap.add_argument("--models", default="opus,sol,neon", help="comma list of model keys from config/models.yaml")
    ap.add_argument("--gaps", default=None, help="comma list of gap minutes, e.g. 0,2,4,6,10,20,31,45")
    ap.add_argument("--repeats", type=int, default=None, help="repeats per cell (3 to 5)")
    ap.add_argument("--variants", default=None, help="comma list to keep: default,long_ttl,keepalive")
    ap.add_argument("--keepalive", action="store_true", help="add the keep-alive ping variant (off by default)")
    ap.add_argument("--db", default=None, help="results sqlite path")
    ap.add_argument("--seed", type=int, default=7, help="mock seed (dry run only)")
    ap.add_argument("--config-dir", default=None)
    return ap.parse_args(argv)


def _csv(s: str | None, cast=str):
    return [cast(x) for x in s.split(",") if x.strip()] if s else None


def build_trials(cfg: Config, args, tiny: bool) -> list[Trial]:
    models = _csv(args.models)
    for m in models:
        if m not in cfg.models:
            raise SystemExit(f"unknown model key '{m}'. Known: {', '.join(cfg.models)}")
    if tiny:
        tcfg = cfg.experiment["tiny"]
        trials: list[Trial] = []
        for m in models:
            for v in cfg.models[m]["variants"]:
                gaps = tcfg["gaps_minutes"] if v == "default" else [0]
                trials += make_trials(cfg, [m], gaps, tcfg["repeats"], False, [v])
            if tcfg.get("keepalive_probe"):
                probe = make_trials(cfg, [m], [1], 1, True, ["keepalive"])
                for p in probe:
                    p.ping_interval_s = 20.0  # fire one ping inside the 1 minute gap
                trials += probe
        trials.sort(key=lambda t: (-t.gap_minutes, t.model, t.variant, t.repeat_index))
        return trials
    gaps = _csv(args.gaps, float) or cfg.experiment["gaps_minutes"]
    repeats = args.repeats or cfg.experiment["repeats"]
    keepalive = args.keepalive or bool(cfg.experiment["keepalive"]["enabled"])
    return make_trials(cfg, models, gaps, repeats, keepalive, _csv(args.variants))


def print_plan(cfg: Config, trials: list[Trial], prefix_chars: int, budget: float | None, label: str) -> dict:
    plan = plan_costs(cfg, trials, prefix_chars)
    print(f"\nPlan ({label}): {len(trials)} trials, about {2 * len(trials)} calls plus pings", file=sys.stderr)
    print(f"  prefix about {plan['prefix_tokens_expected']:,.0f} tokens expected, {plan['prefix_tokens_worst']:,.0f} worst-case estimate", file=sys.stderr)
    for m, d in plan["by_model"].items():
        print(f"  {cfg.models[m]['label']:<18} trials={d['trials']:<4} expected=${d['expected']:.2f}  worst=${d['worst']:.2f}", file=sys.stderr)
    print(f"  TOTAL expected ${plan['expected_total']:.2f}   worst case ${plan['worst_total']:.2f}"
          f"   price snapshot {cfg.prices['as_of']}", file=sys.stderr)
    if budget is not None:
        print(f"  budget cap ${budget:.2f}", file=sys.stderr)
    return plan


async def amain(args) -> int:
    cfg = Config.load(args.config_dir)
    tiny, dry = args.tiny, args.dry_run
    trials = build_trials(cfg, args, tiny)
    label = "tiny" if tiny else "full"
    # In a dry run, use the tiny prefix only when --tiny is also meaningful; dry run uses the full prefix.
    prefix_label = "tiny" if tiny else "full"
    prefix_text = cfg.read_text(cfg.experiment["prefix"][prefix_label])
    hashes = cfg.prefix_hashes()
    import hashlib
    actual_hash = hashlib.sha256(prefix_text.encode("utf-8")).hexdigest()
    if hashes.get(prefix_label) != actual_hash:
        raise SystemExit(f"prefix hash mismatch for '{prefix_label}': file {actual_hash} vs committed {hashes.get(prefix_label)}. "
                         "Rebuild with scripts/build_prefix.py or restore the committed file.")
    plan = print_plan(cfg, trials, len(prefix_text), args.budget_usd, "tiny" if tiny else "full")
    if args.plan:
        return 0

    if not dry:
        if args.budget_usd is None:
            raise SystemExit("real runs need --budget-usd (a hard cap). Use --plan to see the estimate first.")
        if plan["worst_total"] > args.budget_usd and not args.allow_partial:
            raise SystemExit(f"worst-case cost ${plan['worst_total']:.2f} is above the cap ${args.budget_usd:.2f}. "
                             "Raise --budget-usd, reduce --repeats or --gaps, or pass --allow-partial to accept that "
                             "trials may be cut short at the cap.")

    mode = "mock" if dry else ("tiny" if tiny else "real")  # a rehearsal (--dry-run --tiny) is still mock
    clock = VirtualClock() if dry else Clock()
    hit_frac = float(cfg.experiment["hit_min_fraction"])
    providers = {}
    missing_keys = []
    for m in sorted({t.model for t in trials}):
        if dry:
            providers[m] = build_mock_provider(m, cfg.models[m], hit_frac, clock, seed=args.seed)
        else:
            try:
                providers[m] = build_provider(m, cfg.models[m], hit_frac)
            except MissingKeyError as e:
                missing_keys.append(str(e))
    if missing_keys:
        raise SystemExit("; ".join(missing_keys) + ". Set them in your environment (never in a file).")

    db_path = args.db or (Path(cfg.root) / "results" / ("mock" if dry else mode) / "results.sqlite")
    db = ResultsDB(db_path)
    run_id = f"{mode}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:4]}"
    pricer = Pricer(cfg.prices)
    db.insert("runs", {
        "run_id": run_id, "started_at": utc_now(), "mode": mode, "is_mock": int(dry), "prefix_label": prefix_label,
        "prefix_sha256": actual_hash, "price_snapshot_date": pricer.as_of,
        "price_sources_json": json.dumps({m: pricer.source_urls(m) for m in providers}),
        "config_json": json.dumps({"models": {m: cfg.models[m] for m in providers}, "experiment": cfg.experiment,
                                   "n_trials": len(trials)}, default=str),
        "budget_usd": args.budget_usd,
    })
    budget = Budget(args.budget_usd)
    ctx = RunContext(cfg=cfg, run_id=run_id, db=db, clock=clock, pricer=pricer, budget=budget, providers=providers,
                     prefix_body=prefix_text, prefix_sha256=actual_hash, is_mock=dry,
                     prefix_tokens_worst=plan["prefix_tokens_worst"])
    ctx.log(f"run {run_id} mode={mode} trials={len(trials)} db={db_path}")
    work = asyncio.ensure_future(run_all(ctx, trials))
    await asyncio.gather(work, clock.drive(work))
    db.update("runs", "run_id", run_id, {"finished_at": utc_now()})
    s = ctx.stats
    print(f"\nrun {run_id} finished: calls={s['calls']} errors={s['errors']} warnings={s['warnings']} "
          f"trials complete={s['trials_complete']} failed={s['trials_failed']} aborted_by_budget={s['trials_aborted']} "
          f"spent=${budget.spent:.4f}", file=sys.stderr)
    if tiny:
        _tiny_report(db, run_id, cfg, prefix_text, save=not dry)
    print(run_id)
    db.close()
    return 1 if (budget.exhausted or s["trials_failed"]) else 0


def _tiny_report(db: ResultsDB, run_id: str, cfg: Config, prefix_text: str, save: bool = True) -> None:
    """Check each request shape and save measured tokens per character, for better budget plans."""
    rows = db.query("SELECT * FROM calls WHERE run_id=? AND error IS NULL", [run_id])
    measured, problems = {}, []
    for m in cfg.models:
        calls1 = [r for r in rows if r["model"] == m and r["call_kind"] == "write"]
        if calls1:
            r = calls1[0]
            toks = (r["cache_write_tokens"] or 0) + (r["cache_read_tokens"] or 0) + (r["uncached_input_tokens"] or 0)
            measured[m] = {"input_tokens": toks, "chars_per_token": round(len(prefix_text) / max(toks, 1), 3)}
        for r in [x for x in rows if x["model"] == m and x["call_kind"] == "test" and x["gap_minutes"] == 0]:
            if not r["hit"]:
                problems.append(f"{m} {r['variant']}: zero-gap control was NOT a cache hit. Check the cache setup before the full run.")
        for r in [x for x in rows if x["model"] == m and x["call_kind"] == "ping"]:
            if not r["hit"]:
                problems.append(f"{m}: keep-alive ping did not read the cache (hit=0). The ping request shape needs a look.")
    out = Path(cfg.root) / "results" / "measured_tokens_per_char.json"
    if save:
        out.write_text(json.dumps(measured, indent=2) + "\n", encoding="utf-8")
    print("\nTiny run report", file=sys.stderr)
    for m, v in measured.items():
        print(f"  {m}: {v['input_tokens']} input tokens for {len(prefix_text)} chars ({v['chars_per_token']} chars per token)", file=sys.stderr)
    for p in problems or ["all zero-gap controls hit and every ping read the cache"]:
        print(f"  {'PROBLEM' if problems else 'OK'}: {p}", file=sys.stderr)
    if save:
        print(f"  saved {out} (use it to set chars_per_token_expected in config/experiment.yaml)", file=sys.stderr)


def main(argv=None) -> None:
    args = parse_args(argv)
    sys.exit(asyncio.run(amain(args)))


if __name__ == "__main__":
    main()
