"""Export the numbers the blog charts need to blog/chart_data.json.

Every number comes from a results file or a config file, never typed in by hand:
  results/real/results.sqlite           Opus and Sol main run
  results/neon_check/results.sqlite     Neon through the same test code (separate requests)
  results/neon_diag/neon_diag2_*.jsonl  Neon in stored-conversation mode, full prompt size only
  config/models.yaml                    documented cache lifetimes and minimum cacheable sizes
  scripts/make_blog_charts.py           context windows (read from provider model pages on the date stored there)

Usage (repo root, venv active): python scripts/export_chart_data.py [--run-id real-...]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from coffee_break_tax.config import Config  # noqa: E402
import make_blog_charts as mbc  # noqa: E402


def cell_stats(ts: list[dict]) -> dict:
    return {
        "n": len(ts), "kept": sum(t["hit"] for t in ts),
        "call2_cost": round(statistics.mean(t["call2_cost"] for t in ts), 6),
        "call2_cached_tokens": round(statistics.mean(t["read"] for t in ts)),
        "call2_input_tokens": round(statistics.mean(t["read"] + t["write"] + t["uncached"] for t in ts)),
    }


def trial_costs(conn: sqlite3.Connection, run_id: str) -> dict:
    """Mean cost of a whole trial (call 1 plus call 2) per model, variant and gap."""
    rows = conn.execute(
        "SELECT model, variant, gap_minutes, trial_id, SUM(cost_usd) c FROM calls WHERE run_id=? AND error IS NULL "
        "GROUP BY model, variant, gap_minutes, trial_id", (run_id,))
    d: dict[tuple, list[float]] = defaultdict(list)
    for r in rows:
        d[(r["model"], r["variant"], float(r["gap_minutes"]))].append(r["c"])
    return {k: statistics.mean(v) for k, v in d.items()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="latest")
    args = ap.parse_args()
    cfg = Config.load(None)

    conn = sqlite3.connect(ROOT / "results" / "real" / "results.sqlite")
    conn.row_factory = sqlite3.Row
    runs, _ = mbc.pick_runs(conn, args.run_id)
    run = runs[-1]
    trials = mbc.load_trials(conn, [run["run_id"]])
    tcost = trial_costs(conn, run["run_id"])

    nconn = sqlite3.connect(ROOT / "results" / "neon_check" / "results.sqlite")
    nconn.row_factory = sqlite3.Row
    nrun = list(nconn.execute("SELECT * FROM runs ORDER BY started_at"))[-1]
    ntrials = [t for t in mbc.load_trials(nconn, [nrun["run_id"]]) if t["model"] == "neon"]
    conv = mbc.load_neon_conversation(sorted((ROOT / "results" / "neon_diag").glob("neon_diag2_*.jsonl")))

    models = {}
    for m in ("opus", "sol", "neon"):
        mc = cfg.models[m]
        src = trials if m != "neon" else ntrials
        models[m] = {
            "label": mc["label"], "model_id": mc["model_id"],
            "context_window": mbc.CONTEXT_WINDOWS[m][0], "context_window_source": mbc.CONTEXT_WINDOWS[m][1],
            "min_cacheable_tokens": mc["cache"]["min_prefix_tokens"],
            "documented_default_minutes": mc["cache"]["default_ttl_minutes"],
            "documented_long_minutes": mc["cache"]["long_ttl_minutes"],
            "docs": mc["docs"],
            "prompt_tokens": round(statistics.median(t["call1_input"] for t in src if t["model"] == m)),
        }

    by_gap: dict[str, dict[str, list]] = {}
    cells = mbc.cells(trials)
    for m in ("opus", "sol"):
        by_gap[m] = {}
        for v in ("default", "long_ttl"):
            gaps = sorted(g for (mm, vv, g) in cells if mm == m and vv == v)
            by_gap[m][v] = [{"minutes": g, **cell_stats(cells[(m, v, g)]), "trial_cost": round(tcost[(m, v, g)], 6)} for g in gaps]

    ncells = mbc.cells(ntrials)
    neon_separate = [{"seconds": g * 60, **cell_stats(ts)} for (mm, vv, g), ts in sorted(ncells.items())]
    cby: dict[float, list[dict]] = defaultdict(list)
    for t in conv:
        cby[t["gap_s"]].append(t)
    neon_conv = [{"seconds": s, **cell_stats(cby[s])} for s in sorted(cby)]

    out = {
        "generated_from": {
            "main_run": run["run_id"], "main_run_started": run["started_at"], "price_snapshot_date": run["price_snapshot_date"],
            "neon_separate_run": nrun["run_id"],
            "neon_conversation_trials": len(conv),
            "neon_conversation_window_utc": [min(t["started_at"] for t in conv), max(t["started_at"] for t in conv)],
            "context_windows_checked": mbc.CONTEXT_WINDOWS_CHECKED,
        },
        "models": models, "by_gap": by_gap, "neon_separate": neon_separate, "neon_conversation": neon_conv,
    }
    path = ROOT / "blog" / "chart_data.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
