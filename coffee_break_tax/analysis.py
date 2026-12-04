"""Turn a results DB into a CSV export and the headline chart.

Definitions
-----------
trial cost    every call in the trial added up: call 1 (write) + any keep-alive pings + call 2 (test)
reference     for each model, the MEDIAN trial cost of the DEFAULT variant at gap 0 (an uninterrupted session)
pause cost    trial cost minus the reference, in dollars. This is the "coffee-break tax" for that gap.
              For the long-TTL and keep-alive variants it includes what the fix itself costs (bigger write, pings),
              so every line on the chart is the full price of one pause under that setup.
hit rate      share of call 2 requests that read the cache (see hit_min_fraction in config/experiment.yaml)

Only complete trials are used (call 1 and call 2 both succeeded).
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

from .config import Config
from .db import ResultsDB

MODEL_COLOURS = {"opus": "#c2410c", "sol": "#0f766e", "neon": "#6d28d9"}
VARIANT_STYLE = {"default": ("-", "o"), "long_ttl": ("--", "s"), "keepalive": (":", "^")}
VARIANT_LABEL = {"default": "default", "long_ttl": "long TTL", "keepalive": "keep-alive pings"}


def load(db: ResultsDB, run_id: str):
    run = db.query("SELECT * FROM runs WHERE run_id=?", [run_id])
    if not run:
        raise SystemExit(f"run {run_id} not found")
    calls = db.query("SELECT * FROM calls WHERE run_id=? ORDER BY id", [run_id])
    return run[0], calls


def trial_table(calls) -> list[dict]:
    """One row per complete trial with total cost and the call-2 outcome."""
    by_trial: dict[str, list] = defaultdict(list)
    for c in calls:
        by_trial[c["trial_id"]].append(c)
    rows = []
    for tid, cs in by_trial.items():
        ok = [c for c in cs if c["error"] is None]
        test = [c for c in ok if c["call_kind"] == "test"]
        write = [c for c in ok if c["call_kind"] == "write"]
        if not test or not write:
            continue
        first = cs[0]
        rows.append({
            "trial_id": tid, "model": first["model"], "variant": first["variant"], "gap_minutes": first["gap_minutes"],
            "repeat_index": first["repeat_index"], "n_pings": sum(1 for c in ok if c["call_kind"] == "ping"),
            "trial_cost_usd": sum(c["cost_usd"] or 0.0 for c in ok),
            "call1_cost_usd": write[0]["cost_usd"], "call2_cost_usd": test[0]["cost_usd"],
            "ping_cost_usd": sum(c["cost_usd"] or 0.0 for c in ok if c["call_kind"] == "ping"),
            "call2_hit": int(test[0]["hit"] or 0),
            "call2_cache_read_tokens": test[0]["cache_read_tokens"], "call2_cache_write_tokens": test[0]["cache_write_tokens"],
            "call2_uncached_input_tokens": test[0]["uncached_input_tokens"],
        })
    return rows


def summarise(trials: list[dict]) -> tuple[list[dict], dict]:
    ref: dict[str, float] = {}
    for m in {t["model"] for t in trials}:
        base = [t["trial_cost_usd"] for t in trials if t["model"] == m and t["variant"] == "default" and t["gap_minutes"] == 0]
        if base:
            ref[m] = statistics.median(base)
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for t in trials:
        groups[(t["model"], t["variant"], t["gap_minutes"])].append(t)
    out = []
    for (m, v, g), ts in sorted(groups.items()):
        extra = [t["trial_cost_usd"] - ref.get(m, 0.0) for t in ts]
        out.append({
            "model": m, "variant": v, "gap_minutes": g, "n_trials": len(ts),
            "hit_rate": sum(t["call2_hit"] for t in ts) / len(ts),
            "mean_trial_cost_usd": statistics.mean(t["trial_cost_usd"] for t in ts),
            "mean_pause_cost_usd": statistics.mean(extra), "median_pause_cost_usd": statistics.median(extra),
            "min_pause_cost_usd": min(extra), "max_pause_cost_usd": max(extra),
            "reference_trial_cost_usd": ref.get(m),
        })
    return out, ref


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def export_calls(path: Path, calls, pricer_rates: dict) -> None:
    """Every call, with the cost split into its parts so the arithmetic can be checked by hand."""
    rows = []
    for c in calls:
        r = pricer_rates.get(c["model"], {})
        d = {k: c[k] for k in c.keys() if k not in ("request_settings_json",)}
        if r and c["error"] is None:
            M = 1e6
            d.update(
                cost_uncached_input=(c["uncached_input_tokens"] or 0) * r["input"] / M,
                cost_cache_write_short=(c["cache_write_short_tokens"] or 0) * r["cache_write_short"] / M,
                cost_cache_write_long=(c["cache_write_long_tokens"] or 0) * r["cache_write_long"] / M,
                cost_cache_read=(c["cache_read_tokens"] or 0) * r["cache_read"] / M,
                cost_output=(c["output_tokens"] or 0) * r["output"] / M,
            )
        rows.append(d)
    if rows:
        keys: list[str] = []
        for r_ in rows:
            for k in r_:
                if k not in keys:
                    keys.append(k)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)


def make_chart(path: Path, summary: list[dict], run: dict, labels: dict, urls: dict, is_mock: bool, prefix_tokens: int | None) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(11, 9.5), sharex=True, gridspec_kw={"height_ratios": [3, 1.4]})
    cells: dict[tuple, list[dict]] = defaultdict(list)
    for s in summary:
        cells[(s["model"], s["variant"])].append(s)
    for (m, v), rows in sorted(cells.items()):
        rows.sort(key=lambda r: r["gap_minutes"])
        xs = [r["gap_minutes"] for r in rows]
        ys = [r["mean_pause_cost_usd"] for r in rows]
        lo = [r["mean_pause_cost_usd"] - r["min_pause_cost_usd"] for r in rows]
        hi = [r["max_pause_cost_usd"] - r["mean_pause_cost_usd"] for r in rows]
        ls, mk = VARIANT_STYLE.get(v, ("-", "o"))
        colour = MODEL_COLOURS.get(m, None)
        name = f"{labels.get(m, m)}, {VARIANT_LABEL.get(v, v)}"
        ax.errorbar(xs, ys, yerr=[lo, hi], color=colour, linestyle=ls, marker=mk, capsize=3, linewidth=2, label=name, alpha=0.9)
        ax2.plot(xs, [100 * r["hit_rate"] for r in rows], color=colour, linestyle=ls, marker=mk, linewidth=1.5, alpha=0.85)
    ax.axhline(0, color="#444", linewidth=0.8)
    ax.set_ylabel("Extra dollars for one pause (per session)")
    size = f"~{round(prefix_tokens, -3):,.0f}-token" if prefix_tokens else "~50,000-token"
    title = f"The coffee-break tax: what one idle pause costs on a {size} prompt"
    ax.set_title(("MOCK DATA - " if is_mock else "") + title, fontsize=13, fontweight="bold")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, loc="upper left", ncol=2)
    ax2.set_ylabel("Cache hit rate on call 2 (%)")
    ax2.set_xlabel("Minutes idle between call 1 and call 2")
    ax2.set_ylim(-5, 105)
    ax2.grid(alpha=0.3)
    gaps = sorted({s["gap_minutes"] for s in summary})
    ax2.set_xticks(gaps)
    if is_mock:
        for a in (ax, ax2):
            a.text(0.5, 0.5, "MOCK DATA", transform=a.transAxes, fontsize=70 if a is ax else 40, color="red",
                   alpha=0.16, ha="center", va="center", rotation=25, fontweight="bold")
    run_date = str(run["started_at"])[:10]
    src_lines = []
    for m, u in urls.items():
        src_lines.append(f"{labels.get(m, m)}: " + ", ".join(u))
    foot = (f"Run date {run_date} (UTC). Prices as of {run['price_snapshot_date']}. Pause cost = full cost of a session with one idle gap "
            f"minus an uninterrupted default session of the same model; lines show the mean, bars show min to max.\n"
            "Price sources:\n" + "\n".join(src_lines))
    if is_mock:
        foot = "MOCK DATA from simulated providers. Not a measurement. " + foot
    fig.text(0.01, 0.005, foot, fontsize=6.5, va="bottom", ha="left", wrap=True)
    fig.tight_layout(rect=(0, 0.13, 1, 1))
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--db", default=None, help="results sqlite (default: newest of results/real, results/tiny, results/mock)")
    ap.add_argument("--run-id", default="latest")
    ap.add_argument("--out", default=None, help="output folder (default: next to the db)")
    args = ap.parse_args(argv)
    cfg = Config.load()
    if args.db:
        db_path = Path(args.db)
    else:
        cands = [p for p in (cfg.root / "results").glob("*/results.sqlite")]
        if not cands:
            raise SystemExit("no results found. Run the experiment first.")
        db_path = max(cands, key=lambda p: p.stat().st_mtime)
    db = ResultsDB(db_path)
    run_id = db.latest_run_id() if args.run_id == "latest" else args.run_id
    run, calls = load(db, run_id)
    out = Path(args.out) if args.out else db_path.parent
    out.mkdir(parents=True, exist_ok=True)
    trials = trial_table(calls)
    summary, ref = summarise(trials)
    if not summary:
        raise SystemExit("no complete trials to analyse")
    missing = [m for m in {t["model"] for t in trials} if m not in ref]
    if missing:
        print(f"WARNING: no default-variant gap-0 control for {missing}; pause cost is measured from $0", flush=True)
    labels = {k: v["label"] for k, v in cfg.models.items()}
    urls = json.loads(run["price_sources_json"] or "{}")
    is_mock = bool(run["is_mock"])
    rates = cfg.prices["models"]
    write_csv(out / "summary_by_gap.csv", summary)
    write_csv(out / "trials.csv", trials)
    export_calls(out / "calls_export.csv", calls, rates)
    full_tokens = None
    firsts = [c for c in calls if c["call_kind"] == "write" and c["error"] is None]
    if firsts:
        c = firsts[0]
        full_tokens = (c["cache_write_tokens"] or 0) + (c["cache_read_tokens"] or 0) + (c["uncached_input_tokens"] or 0)
    chart = out / ("headline_chart_MOCK_DATA.png" if is_mock else "headline_chart.png")
    make_chart(chart, summary, dict(run), labels, urls, is_mock, full_tokens)
    print(f"run {run_id}: {len(trials)} complete trials")
    print(f"wrote {chart}")
    print(f"wrote {out / 'summary_by_gap.csv'}, {out / 'trials.csv'}, {out / 'calls_export.csv'}")


if __name__ == "__main__":
    main()
