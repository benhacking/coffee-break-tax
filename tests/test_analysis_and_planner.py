from pathlib import Path

from coffee_break_tax import analysis
from coffee_break_tax.config import Config
from coffee_break_tax.planner import make_trials, plan_costs

from helpers import run_cli


def test_plan_costs_scale_with_repeats():
    cfg = Config.load()
    chars = len(cfg.read_text(cfg.experiment["prefix"]["full"]))
    p3 = plan_costs(cfg, make_trials(cfg, ["opus", "sol", "neon"], cfg.experiment["gaps_minutes"], 3, False), chars)
    p5 = plan_costs(cfg, make_trials(cfg, ["opus", "sol", "neon"], cfg.experiment["gaps_minutes"], 5, False), chars)
    assert 0 < p3["expected_total"] < p3["worst_total"]
    assert abs(p5["expected_total"] / p3["expected_total"] - 5 / 3) < 0.01


def test_analysis_makes_chart_and_csvs_labelled_mock(tmp_path):
    db = tmp_path / "r.sqlite"
    run_cli(["--dry-run", "--repeats", "2", "--keepalive", "--db", str(db)])
    out = tmp_path / "out"
    analysis.main(["--db", str(db), "--out", str(out)])
    chart = out / "headline_chart_MOCK_DATA.png"
    assert chart.exists() and chart.stat().st_size > 20_000
    for f in ("summary_by_gap.csv", "trials.csv", "calls_export.csv"):
        assert (out / f).read_text().count("\n") > 10
    header = (out / "summary_by_gap.csv").read_text().splitlines()[0]
    assert "mean_pause_cost_usd" in header and "hit_rate" in header


def test_pause_cost_is_zero_for_default_gap_zero(tmp_path):
    db = tmp_path / "r.sqlite"
    run_cli(["--dry-run", "--repeats", "3", "--db", str(db)])
    from coffee_break_tax.db import ResultsDB
    d = ResultsDB(db)
    run, calls = analysis.load(d, d.latest_run_id())
    summary, ref = analysis.summarise(analysis.trial_table(calls))
    zero = [s for s in summary if s["variant"] == "default" and s["gap_minutes"] == 0]
    assert zero and all(abs(s["median_pause_cost_usd"]) < 1e-9 for s in zero)
    opus6 = [s for s in summary if s["model"] == "opus" and s["variant"] == "default" and s["gap_minutes"] == 6][0]
    assert opus6["mean_pause_cost_usd"] > 0.2      # a full 5 minute write (about $0.25) replaces a cheap read
