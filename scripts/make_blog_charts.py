"""Blog charts for the coffee-break tax experiment (brief section 7.2).

Reads a results DB and writes three PNGs:

  1_tokens_on_call2      what call 2 was billed as: cache read, cache write or normal input (mean tokens)
  2_context_window       measured prefix size against each model's context window
  3_hit_share_by_gap     share of call 2 requests that hit the cache, with the mean call 2 cost on each bar

The summary figure (pause cost against gap) is headline_chart.png from coffee_break_tax.analysis.

Usage (from the repo root, venv active):
  python scripts/make_blog_charts.py --db results/mock/results.sqlite          # develop on MOCK DATA
  python scripts/make_blog_charts.py --db results/real/results.sqlite          # latest real run
  python scripts/make_blog_charts.py --db results/real/results.sqlite --run-id all   # pool compatible runs

Gemini 4 Neon is added from two extra sources when they exist and the main run is real (skip with --no-neon):
  results/neon_check/results.sqlite     Neon through the same test code as the other models (separate requests)
  results/neon_diag/neon_diag2_*.jsonl  Neon in stored-conversation mode at the full prompt size, pauses in seconds

Only complete trials are used (call 1 and call 2 both succeeded), the same rule as analysis.py.
With --run-id all, only runs with the same prefix hash and price snapshot date as the latest run are pooled.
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

from coffee_break_tax.config import Config  # noqa: E402

# Context windows, read from each provider's own model page on 2026-12-02. Re-check before publishing.
CONTEXT_WINDOWS = {
    "opus": (1_000_000, "https://platform.claude.com/docs/en/about-claude/models/overview"),
    "sol": (1_050_000, "https://developers.openai.com/api/docs/models/gpt-6.2-sol"),
    "neon": (1_048_576, "https://aistudio.google.com/docs/models/gemini-4-neon"),
}
CONTEXT_WINDOWS_CHECKED = "2026-12-02"

MODEL_ORDER = ["opus", "sol", "neon"]
MODEL_COLOURS = {"opus": "#c2410c", "sol": "#0f766e", "neon": "#6d28d9"}  # same as analysis.py
VARIANT_ORDER = ["default", "long_ttl", "keepalive"]
VARIANT_LABEL = {"default": "Default", "long_ttl": "Long TTL", "keepalive": "Keep-alive pings"}
VARIANT_INLINE = {"default": "default", "long_ttl": "long TTL", "keepalive": "keep-alive pings"}
VARIANT_COLOURS = {"default": "#257de0", "long_ttl": "#f47230", "keepalive": "#00b894"}
TOKEN_PARTS = [  # (trial field, legend label, colour)
    ("read", "Cache read (cheap)", "#257de0"),
    ("write", "Cache write (full price plus surcharge)", "#f47230"),
    ("uncached", "Normal input (full price)", "#00b894"),
]
INK, INK_SOFT, GRID = "#191919", "#666666", "#e4e4e4"
CONV_COLOUR = "#00b894"           # Neon stored-conversation series (third slot of the validated palette)
CONV_LABEL = "Stored conversation mode (Gemini only)"
CONV_MIN_INPUT = 40_000           # only full-prompt trials, so Neon is like for like with the other models


def fmt_gap(g: float) -> str:
    return f"{g:g}"


# ---------------------------------------------------------------- data

def pick_runs(conn: sqlite3.Connection, run_id: str) -> tuple[list[sqlite3.Row], list[str]]:
    runs = list(conn.execute("SELECT * FROM runs ORDER BY started_at"))
    if not runs:
        raise SystemExit("no runs in this DB")
    notes: list[str] = []
    if run_id == "latest":
        return [runs[-1]], notes
    if run_id != "all":
        chosen = [r for r in runs if r["run_id"] == run_id]
        if not chosen:
            raise SystemExit(f"run {run_id} not found")
        return chosen, notes
    last = runs[-1]
    keep = [r for r in runs if r["prefix_sha256"] == last["prefix_sha256"]
            and r["price_snapshot_date"] == last["price_snapshot_date"] and r["is_mock"] == last["is_mock"]]
    dropped = [r["run_id"] for r in runs if r not in keep]
    notes.append(f"pooled {len(keep)} runs with the same prefix hash and price date: " + ", ".join(r["run_id"] for r in keep))
    if dropped:
        notes.append("left out (different prefix, price date or mock flag): " + ", ".join(dropped))
    return keep, notes


def load_trials(conn: sqlite3.Connection, run_ids: list[str]) -> list[dict]:
    marks = ",".join("?" for _ in run_ids)
    calls = list(conn.execute(f"SELECT * FROM calls WHERE run_id IN ({marks}) ORDER BY id", run_ids))
    by_trial: dict[tuple, list] = defaultdict(list)
    for c in calls:
        by_trial[(c["run_id"], c["trial_id"])].append(c)
    out = []
    for cs in by_trial.values():
        ok = [c for c in cs if c["error"] is None]
        write = [c for c in ok if c["call_kind"] == "write"]
        test = [c for c in ok if c["call_kind"] == "test"]
        if not write or not test:
            continue
        w, t = write[0], test[0]
        out.append({
            "model": w["model"], "model_id": w["model_id"], "variant": w["variant"], "gap": float(w["gap_minutes"]),
            "call1_input": (w["cache_write_tokens"] or 0) + (w["cache_read_tokens"] or 0) + (w["uncached_input_tokens"] or 0),
            "read": t["cache_read_tokens"] or 0, "write": t["cache_write_tokens"] or 0,
            "uncached": t["uncached_input_tokens"] or 0,
            "hit": int(t["hit"] or 0), "call2_cost": float(t["cost_usd"] or 0.0),
        })
    return out


def load_neon_conversation(paths: list[Path]) -> list[dict]:
    """Neon stored-conversation trials (scripts/neon_diag2.py output), full prompt size only."""
    out = []
    for path in paths:
        by_trial: dict[str, dict[int, dict]] = defaultdict(dict)
        for line in path.read_text().splitlines():
            r = json.loads(line)
            if r.get("test") == "D_gap" and "error" not in r:
                by_trial[r["trial"]][r["call"]] = r
        for calls in by_trial.values():
            if 1 not in calls or 2 not in calls or calls[1]["total_input"] < CONV_MIN_INPUT:
                continue
            c1, c2 = calls[1], calls[2]
            out.append({
                "gap_s": float(round(c2["gap_s"])), "call1_input": c1["total_input"], "read": c2["cached"], "write": 0,
                "uncached": c2["total_input"] - c2["cached"], "hit": int(c2["cached"] > 0),
                "call2_cost": float(c2["cost_usd"]), "started_at": c2["started_at"],
            })
    return out


def cells(trials: list[dict]) -> dict[tuple, list[dict]]:
    d: dict[tuple, list[dict]] = defaultdict(list)
    for t in trials:
        d[(t["model"], t["variant"], t["gap"])].append(t)
    return d


# ---------------------------------------------------------------- shared chart furniture

class Meta:
    def __init__(self, cfg: Config, runs: list[sqlite3.Row], trials: list[dict], notes: list[str]) -> None:
        self.cfg = cfg
        self.is_mock = any(r["is_mock"] for r in runs)
        self.dates = sorted({str(r["started_at"])[:10] for r in runs})
        self.price_dates = sorted({str(r["price_snapshot_date"]) for r in runs})
        self.prefix_labels = sorted({str(r["prefix_label"]) for r in runs})
        self.models = [m for m in MODEL_ORDER if any(t["model"] == m for t in trials)]
        self.model_ids = {m: next(t["model_id"] for t in trials if t["model"] == m) for m in self.models}
        self.variants = [v for v in VARIANT_ORDER if any(t["variant"] == v for t in trials)]
        self.gaps = sorted({t["gap"] for t in trials})
        self.notes = notes
        ns = sorted({len(v) for v in cells(trials).values()})
        self.n_text = f"n = {ns[0]} trials per bar" if len(ns) == 1 else f"n = {ns[0]} to {ns[-1]} trials per bar"
        self.neon_conv: list[dict] = []   # filled in main() when the Neon stored-conversation files are present

    def label(self, m: str) -> str:
        return self.cfg.models.get(m, {}).get("label", m)

    def footer(self, extra: str = "") -> str:
        ids = ", ".join(self.model_ids[m] for m in self.models)
        lines = [
            f"Run date {' and '.join(self.dates)} (UTC). Prices as of {' and '.join(self.price_dates)}. "
            f"One account, one day, per pause (not per month). {self.n_text}.",
            f"Models: {ids}. Prefix: {', '.join(self.prefix_labels)}." + (f" {extra}" if extra else ""),
        ]
        lines += self.notes
        if self.is_mock:
            lines.insert(0, "MOCK DATA from simulated providers. Not a measurement.")
        return "\n".join(lines)

    def title(self, text: str) -> str:
        return ("MOCK DATA: " if self.is_mock else "") + text


def style_axes(ax) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK_SOFT, length=0, labelsize=9)
    ax.set_axisbelow(True)


def stamp_mock(fig, meta: Meta) -> None:
    if meta.is_mock:
        fig.text(0.5, 0.5, "MOCK DATA", fontsize=90, color="red", alpha=0.10, ha="center", va="center",
                 rotation=25, fontweight="bold", zorder=100)


def finish(fig, path: Path, meta: Meta, extra: str = "", bottom: float = 0.12) -> None:
    fig.text(0.01, 0.01, meta.footer(extra), fontsize=7, color=INK_SOFT, va="bottom", ha="left")
    stamp_mock(fig, meta)
    fig.savefig(path, dpi=170, facecolor="white")
    print(f"wrote {path}")


# ---------------------------------------------------------------- chart 1: tokens on call 2

def chart_tokens(plt, trials: list[dict], meta: Meta, path: Path) -> None:
    c = cells(trials)
    nrows, ncols = len(meta.models), len(meta.variants)
    fig, axes = plt.subplots(nrows, ncols, figsize=(4.3 * ncols + 1.2, 2.5 * nrows + 2.2), squeeze=False, sharey=True)
    xs = list(range(len(meta.gaps)))
    for i, m in enumerate(meta.models):
        for j, v in enumerate(meta.variants):
            ax = axes[i][j]
            have = [(k, g) for k, g in enumerate(meta.gaps) if (m, v, g) in c]
            if not have and m == "neon" and v == "long_ttl" and meta.neon_conv:
                by_s: dict[float, list[dict]] = defaultdict(list)
                for t in meta.neon_conv:
                    by_s[t["gap_s"]].append(t)
                secs = sorted(by_s)
                bottoms = [0.0] * len(secs)
                for field, _lab, colour in TOKEN_PARTS:
                    vals = [statistics.mean(t[field] for t in by_s[sec]) for sec in secs]
                    ax.bar(range(len(secs)), vals, bottom=bottoms, width=0.62, color=colour, edgecolor="white", linewidth=1.2)
                    bottoms = [b + x for b, x in zip(bottoms, vals)]
                style_axes(ax)
                ax.grid(axis="y", color=GRID, linewidth=0.8)
                ax.set_xticks(range(len(secs)))
                ax.set_xticklabels([f"{sec:g}" for sec in secs])
                ax.set_title(f"{meta.label(m)}, stored conversation mode", fontsize=10, color=INK, loc="left")
                ax.set_xlabel("Seconds idle before call 2 (not minutes)", fontsize=9, color=INK_SOFT)
                continue
            if not have:
                ax.axis("off")
                ax.text(0.5, 0.5, f"No {VARIANT_INLINE[v]} option\nfor this model" if v == "long_ttl" else "Not run",
                        transform=ax.transAxes, ha="center", va="center", fontsize=9, color=INK_SOFT)
                continue
            bottoms = [0.0] * len(have)
            for field, _lab, colour in TOKEN_PARTS:
                vals = [statistics.mean(t[field] for t in c[(m, v, g)]) for _k, g in have]
                ax.bar([k for k, _g in have], vals, bottom=bottoms, width=0.62, color=colour, edgecolor="white", linewidth=1.2)
                bottoms = [b + x for b, x in zip(bottoms, vals)]
            style_axes(ax)
            ax.grid(axis="y", color=GRID, linewidth=0.8)
            ax.set_xticks(xs)
            ax.set_xticklabels([fmt_gap(g) for g in meta.gaps])
            ax.yaxis.set_major_formatter(lambda y, _p: f"{y / 1000:.0f}K" if y else "0")
            what = "separate requests (same test as above)" if m == "neon" and meta.neon_conv else VARIANT_INLINE[v]
            ax.set_title(f"{meta.label(m)}, {what}", fontsize=10, color=INK, loc="left")
            if j == 0:
                ax.set_ylabel("Input tokens on call 2 (mean)", fontsize=9, color=INK_SOFT)
            if i == nrows - 1 or not any((meta.models[r], v, g) in c for r in range(i + 1, nrows) for g in meta.gaps):
                ax.set_xlabel("Minutes idle before call 2", fontsize=9, color=INK_SOFT)
    from matplotlib.patches import Patch
    fig.legend(handles=[Patch(color=col, label=lab) for _f, lab, col in TOKEN_PARTS], loc="upper left",
               bbox_to_anchor=(0.01, 0.945), ncol=3, frameon=False, fontsize=9)
    fig.suptitle(meta.title("After the pause, is the prompt read from cache or paid for again?"),
                 fontsize=13, fontweight="bold", color=INK, x=0.01, ha="left")
    fig.tight_layout(rect=(0, 0.09, 1, 0.92))
    finish(fig, path, meta, "Bars show mean tokens over the trials in each cell, from the API usage fields.")
    plt.close(fig)


# ---------------------------------------------------------------- chart 2: context window

def chart_context(plt, trials: list[dict], meta: Meta, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(10, 1.15 * len(meta.models) + 2.4))
    ys = list(range(len(meta.models)))[::-1]
    for y, m in zip(ys, meta.models):
        window, _url = CONTEXT_WINDOWS[m]
        prefix = statistics.median(t["call1_input"] for t in trials if t["model"] == m)
        ax.barh(y, window, height=0.5, color="#ededed")
        ax.barh(y, prefix, height=0.5, color=MODEL_COLOURS[m])
        ax.text(prefix + window * 0.012, y, f"Test prompt: {prefix:,.0f} tokens, {100 * prefix / window:.1f}% of the window",
                va="center", ha="left", fontsize=9.5, color=INK)
        ax.text(window, y + 0.34, f"Context window {window:,} tokens", va="bottom", ha="right", fontsize=8, color=INK_SOFT)
    ax.set_yticks(ys)
    ax.set_yticklabels([meta.label(m) for m in meta.models], fontsize=10, color=INK)
    style_axes(ax)
    ax.spines["left"].set_visible(False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.xaxis.set_major_formatter(lambda x, _p: "0" if not x else (f"{x / 1e6:g}M" if x >= 1e6 else f"{x / 1000:.0f}K"))
    ax.set_xlabel("Tokens", fontsize=9, color=INK_SOFT)
    ax.set_ylim(-0.6, len(meta.models) - 0.25)
    ax.set_title(meta.title("The test prompt fills about 5% of each context window"),
                 fontsize=13, fontweight="bold", color=INK, loc="left", pad=14)
    fig.tight_layout(rect=(0, 0.27, 1, 1))
    srcs = "\n".join("  " + CONTEXT_WINDOWS[m][1] for m in meta.models)
    finish(fig, path, meta, "Prefix size is the median call 1 input tokens from the usage fields.\n"
                            f"Context windows read from provider model pages on {CONTEXT_WINDOWS_CHECKED}:\n{srcs}")
    plt.close(fig)


# ---------------------------------------------------------------- chart 3: hit share by gap, per model

def cliffs(cfg: Config, m: str, gaps: list[float]) -> tuple[list[tuple[float, str, str]], list[str]]:
    """Documented cache lifetimes as (x position between bars, label, variant), plus notes for ones off the axis."""
    cache = cfg.models[m]["cache"]
    lines, notes = [], []
    for variant, key, word in (("default", "default_ttl_minutes", "default"), ("long_ttl", "long_ttl_minutes", "long TTL")):
        ttl = cache.get(key)
        if ttl is None:
            if variant == "default":
                notes.append("No documented lifetime, so no line: only measured data")
            continue
        human = f"{ttl:g} min" if ttl < 120 else f"{ttl / 60:g} hours"
        minimum = " minimum" if m == "sol" and variant == "default" else ""
        below = [k for k, g in enumerate(gaps) if g < ttl]
        above = [k for k, g in enumerate(gaps) if g >= ttl]
        if below and above:
            lines.append(((below[-1] + above[0]) / 2, f"Documented {word} lifetime: {human}{minimum}", variant))
        else:
            notes.append(f"Documented {word} lifetime {human}{minimum} is beyond the longest gap tested")
    return lines, notes


def neon_hits_panel(ax, c: dict[tuple, list[dict]], meta: Meta) -> None:
    """Neon gets its own x-axis in SECONDS: separate requests (the default test) next to stored-conversation mode."""
    separate = {g * 60.0: ts for (mm, v, g), ts in c.items() if mm == "neon" and v == "default"}
    conv: dict[float, list[dict]] = defaultdict(list)
    for t in meta.neon_conv:
        conv[t["gap_s"]].append(t)
    secs = sorted(set(separate) | set(conv))
    width = 0.4
    for j, (colour, data) in enumerate(((VARIANT_COLOURS["default"], separate), (CONV_COLOUR, conv))):
        for k, sec in enumerate(secs):
            ts = data.get(sec)
            if not ts:
                continue
            share = 100 * sum(t["hit"] for t in ts) / len(ts)
            x = k - 0.4 + width * (j + 0.5)
            ax.bar(x, share, width=width * 0.88, color=colour)
            if share == 0:
                ax.plot([x - width * 0.44, x + width * 0.44], [0.6, 0.6], color=colour, linewidth=2.5)
            cost = statistics.mean(t["call2_cost"] for t in ts)
            ax.text(x, share + 3, f"${cost:.3f}", ha="center", va="bottom", fontsize=7.5, color=INK, rotation=90)
    style_axes(ax)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_ylim(0, 150)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.yaxis.set_major_formatter(lambda y, _p: f"{y:.0f}%")
    ax.set_xlim(-0.6, len(secs) - 0.4)
    ax.set_xticks(range(len(secs)))
    ax.set_xticklabels([f"{sec:g}" for sec in secs])
    ax.set_ylabel("Cache kept for call 2\n(share of trials)", fontsize=9, color=INK_SOFT)
    ax.set_xlabel("Seconds idle before call 2 (not minutes)", fontsize=9, color=INK_SOFT)
    ax.set_title(meta.label("neon") + "   (No documented lifetime. Pauses here are in seconds. "
                 "Blue is separate requests, the same test as the panels above)", fontsize=10.5, color=INK, loc="left")


def chart_hits(plt, trials: list[dict], meta: Meta, path: Path) -> None:
    c = cells(trials)
    n = len(meta.models)
    fig, axes = plt.subplots(n, 1, figsize=(12.5, 3.5 * n + 1.9), squeeze=False)
    for ax, m in zip([a[0] for a in axes], meta.models):
        if m == "neon" and meta.neon_conv:
            neon_hits_panel(ax, c, meta)
            continue
        variants = [v for v in meta.variants if any((m, v, g) in c for g in meta.gaps)]
        width = 0.8 / max(len(variants), 1)
        for j, v in enumerate(variants):
            for k, g in enumerate(meta.gaps):
                ts = c.get((m, v, g))
                if not ts:
                    continue
                share = 100 * sum(t["hit"] for t in ts) / len(ts)
                x = k - 0.4 + width * (j + 0.5)
                ax.bar(x, share, width=width * 0.88, color=VARIANT_COLOURS[v])
                if share == 0:  # a zero bar draws nothing, so mark where it would be
                    ax.plot([x - width * 0.44, x + width * 0.44], [0.6, 0.6], color=VARIANT_COLOURS[v], linewidth=2.5)
                cost = statistics.mean(t["call2_cost"] for t in ts)
                ax.text(x, share + 3, f"${cost:.3f}", ha="center", va="bottom", fontsize=7.5, color=INK, rotation=90)
        lines, notes = cliffs(meta.cfg, m, meta.gaps)
        for x, text, _v in lines:
            ax.axvline(x, color=INK_SOFT, linestyle="--", linewidth=1)
            ax.text(x + 0.06, 148, text, fontsize=8, color=INK_SOFT, va="top", ha="left")
        style_axes(ax)
        ax.grid(axis="y", color=GRID, linewidth=0.8)
        ax.set_ylim(0, 150)
        ax.set_yticks([0, 25, 50, 75, 100])
        ax.yaxis.set_major_formatter(lambda y, _p: f"{y:.0f}%")
        ax.set_xlim(-0.6, len(meta.gaps) - 0.4)
        ax.set_xticks(range(len(meta.gaps)))
        ax.set_xticklabels([fmt_gap(g) for g in meta.gaps])
        ax.set_ylabel("Cache kept for call 2\n(share of trials)", fontsize=9, color=INK_SOFT)
        ax.set_title(meta.label(m) + ("   (" + ". ".join(notes) + ")" if notes else ""), fontsize=10.5, color=INK, loc="left")
        ax.set_xlabel("Minutes idle before call 2", fontsize=9, color=INK_SOFT)
    from matplotlib.patches import Patch
    handles = [Patch(color=VARIANT_COLOURS[v], label=VARIANT_LABEL[v]) for v in meta.variants]
    if meta.neon_conv and "neon" in meta.models:
        handles.append(Patch(color=CONV_COLOUR, label=CONV_LABEL))
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.01, 0.955), ncol=len(handles), frameon=False, fontsize=9)
    fig.suptitle(meta.title("Was the cache kept through the pause? Share of trials, and the cost of call 2"),
                 fontsize=13, fontweight="bold", color=INK, x=0.01, ha="left")
    fig.tight_layout(rect=(0, 0.075, 1, 0.94))
    finish(fig, path, meta, "The dollar figure on each bar is the mean cost of call 2 alone.")
    plt.close(fig)


# ---------------------------------------------------------------- main

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--db", default=str(ROOT / "results" / "real" / "results.sqlite"))
    ap.add_argument("--run-id", default="latest", help="latest (default), a run id, or all (pool compatible runs)")
    ap.add_argument("--out", default=None, help="output folder (default: charts/ next to the DB)")
    ap.add_argument("--config-dir", default=None)
    ap.add_argument("--no-neon", action="store_true", help="do not add the separate Gemini 4 Neon results")
    args = ap.parse_args(argv)
    db_path = Path(args.db)
    if not db_path.exists():
        raise SystemExit(f"{db_path} not found")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    runs, notes = pick_runs(conn, args.run_id)
    trials = load_trials(conn, [r["run_id"] for r in runs])
    if not trials:
        raise SystemExit("no complete trials to chart")
    cfg = Config.load(args.config_dir)
    neon_conv: list[dict] = []
    real = not any(r["is_mock"] for r in runs)
    if real and not args.no_neon and not any(t["model"] == "neon" for t in trials):
        check_db = ROOT / "results" / "neon_check" / "results.sqlite"
        if check_db.exists():
            nconn = sqlite3.connect(check_db)
            nconn.row_factory = sqlite3.Row
            nruns = [r for r in nconn.execute("SELECT * FROM runs ORDER BY started_at") if not r["is_mock"]
                     and r["prefix_sha256"] == runs[-1]["prefix_sha256"]]
            ntrials = [t for t in load_trials(nconn, [r["run_id"] for r in nruns]) if t["model"] == "neon"]
            if ntrials:
                trials += ntrials
                runs = runs + nruns
                notes.append("Gemini separate-request bars: run " + ", ".join(r["run_id"] for r in nruns)
                             + f" ({len(ntrials)} trials, same test code and prompt as the other two models).")
        neon_conv = load_neon_conversation(sorted((ROOT / "results" / "neon_diag").glob("neon_diag2_*.jsonl")))
        if neon_conv:
            times = sorted(t["started_at"] for t in neon_conv)
            notes.append(f"Gemini stored-conversation bars: {len(neon_conv)} trials at the full prompt size, one request at a time, "
                         f"{times[0][11:16]} to {times[-1][11:16]} UTC on {times[0][:10]}. Other Gemini request shapes tried that day are not shown.")
    meta = Meta(cfg, runs, trials, notes)
    meta.neon_conv = neon_conv if "neon" in meta.models else []
    out = Path(args.out) if args.out else db_path.parent / "charts"
    out.mkdir(parents=True, exist_ok=True)
    tag = "_MOCK_DATA" if meta.is_mock else ""

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    print(f"runs: {', '.join(r['run_id'] for r in runs)}; {len(trials)} complete trials; {meta.n_text}")
    for line in notes:
        print(line)
    chart_tokens(plt, trials, meta, out / f"1_tokens_on_call2{tag}.png")
    chart_context(plt, trials, meta, out / f"2_context_window{tag}.png")
    chart_hits(plt, trials, meta, out / f"3_hit_share_by_gap{tag}.png")


if __name__ == "__main__":
    main()
