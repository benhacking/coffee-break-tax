"""Print the budget estimate by model and variant for 3 and 5 repeats (no network). Uses config/ only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coffee_break_tax.config import Config  # noqa: E402
from coffee_break_tax.planner import make_trials, plan_costs  # noqa: E402

cfg = Config.load()
chars = len(cfg.read_text(cfg.experiment["prefix"]["full"]))
gaps = cfg.experiment["gaps_minutes"]
print(f"prices as of {cfg.prices['as_of']}, prefix {chars:,} chars, gaps {gaps}")
for repeats in (3, 5):
    print(f"\n=== {repeats} repeats ===")
    for keepalive in (False, True):
        tot_e = tot_w = 0.0
        label = "with keep-alive variant" if keepalive else "default + long-TTL variants"
        print(f"-- {label}")
        for m in cfg.models:
            vs = list(cfg.models[m]["variants"]) + (["keepalive"] if keepalive else [])
            for v in vs:
                ts = make_trials(cfg, [m], gaps, repeats, False, [v]) if v != "keepalive" else make_trials(cfg, [m], gaps, repeats, True, ["keepalive"])
                p = plan_costs(cfg, ts, chars)
                e, w = p["expected_total"], p["worst_total"]
                tot_e += e
                tot_w += w
                print(f"   {cfg.models[m]['label']:<16} {v:<10} trials={len(ts):<3} expected ${e:7.2f}   worst case ${w:7.2f}")
        print(f"   TOTAL expected ${tot_e:.2f}, worst case ${tot_w:.2f}")
