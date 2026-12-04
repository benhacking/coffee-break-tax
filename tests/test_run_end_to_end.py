"""Full dry runs on the virtual clock: no network, no cost."""
from coffee_break_tax.config import Config
from coffee_break_tax.planner import make_trials

from helpers import rows, run_cli


def test_dry_run_rows_and_cache_behaviour(tmp_path):
    db = str(tmp_path / "r.sqlite")
    code = run_cli(["--dry-run", "--repeats", "2", "--keepalive", "--db", db])
    assert code == 0
    cfg = Config.load()
    n_trials = len(make_trials(cfg, ["opus", "sol", "neon"], cfg.experiment["gaps_minutes"], 2, True))
    assert rows(db, "select count(*) c from trials where status='complete'")[0]["c"] == n_trials
    tests = rows(db, "select * from calls where call_kind='test'")
    writes = rows(db, "select * from calls where call_kind='write'")
    assert len(tests) == len(writes) == n_trials
    assert rows(db, "select count(*) c from calls where is_mock=0")[0]["c"] == 0
    assert rows(db, "select count(*) c from calls where error is not null")[0]["c"] == 0
    # required columns are populated
    r = tests[0]
    for col in ("run_id", "model", "variant", "gap_minutes", "repeat_index", "started_at", "cache_write_tokens",
                "cache_read_tokens", "uncached_input_tokens", "output_tokens", "cost_usd", "price_snapshot_date", "raw_usage_json"):
        assert r[col] is not None, col
    # zero-gap control hits everywhere on the default variant (mock Sol has a tiny routing-miss chance)
    zero = rows(db, "select model, avg(hit) h from calls where call_kind='test' and gap_minutes=0 and variant='default' group by model")
    assert all(z["h"] >= 0.5 for z in zero)
    # Opus default (5 min TTL): hit at 4 minutes, miss at 6. Long TTL and keep-alive keep it warm.
    def hit(model, variant, gap):
        return rows(db, "select avg(hit) h from calls where call_kind='test' and model=? and variant=? and gap_minutes=?",
                    (model, variant, gap))[0]["h"]
    assert hit("opus", "default", 4) == 1 and hit("opus", "default", 6) == 0
    assert hit("opus", "long_ttl", 45) == 1 and hit("opus", "keepalive", 45) == 1
    assert hit("sol", "default", 20) == 1
    # keep-alive pings were sent only where the gap is long enough
    pings = rows(db, "select gap_minutes, count(*) c from calls where call_kind='ping' and model='opus' group by gap_minutes, trial_id")
    assert pings and all(p["gap_minutes"] >= 6 for p in pings)
    # actual gaps are exact on the virtual clock
    g = rows(db, "select actual_gap_seconds a, gap_minutes g from calls where call_kind='test'")
    assert all(abs(x["a"] - x["g"] * 60) < 1e-6 for x in g)


def test_dry_run_costs_use_config_prices(tmp_path):
    db = str(tmp_path / "r.sqlite")
    run_cli(["--dry-run", "--repeats", "1", "--models", "opus", "--gaps", "0", "--db", db])
    r = rows(db, "select * from calls where model='opus' and call_kind='write'")[0]
    expect = (r["uncached_input_tokens"] * 4 + r["cache_write_short_tokens"] * 5 + r["cache_write_long_tokens"] * 8
              + r["cache_read_tokens"] * 0.2 + r["output_tokens"] * 20) / 1e6
    assert abs(r["cost_usd"] - expect) < 1e-9
    assert r["cache_write_short_tokens"] > 40_000 and r["cache_read_tokens"] == 0


def test_budget_cap_aborts_before_overspending(tmp_path):
    db = str(tmp_path / "r.sqlite")
    code = run_cli(["--dry-run", "--repeats", "3", "--budget-usd", "2.0", "--db", db])
    assert code == 1
    spent = rows(db, "select sum(cost_usd) s from calls")[0]["s"]
    assert 0 < spent <= 2.0
    assert rows(db, "select count(*) c from trials where status='aborted_budget'")[0]["c"] > 0


def test_real_run_requires_budget_and_keys(tmp_path, monkeypatch):
    import pytest
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit) as e:
        run_cli(["--tiny", "--db", str(tmp_path / "x.sqlite")])
    assert "--budget-usd" in str(e.value)
    with pytest.raises(SystemExit) as e:
        run_cli(["--tiny", "--budget-usd", "5", "--db", str(tmp_path / "x.sqlite")])
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        assert f"{name} is not set" in str(e.value)


def test_worst_case_above_cap_is_refused(tmp_path, monkeypatch):
    import pytest
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(k, "x" * 16)
    with pytest.raises(SystemExit) as e:
        run_cli(["--budget-usd", "1", "--db", str(tmp_path / "x.sqlite")])
    assert "worst-case" in str(e.value)


def test_tiny_dry_run_covers_each_request_shape(tmp_path):
    db = str(tmp_path / "t.sqlite")
    assert run_cli(["--dry-run", "--tiny", "--budget-usd", "5", "--db", db]) == 0   # rehearsal on mocks
    assert rows(db, "select count(*) c from calls where error is not null")[0]["c"] == 0
    assert rows(db, "select count(*) c from calls where call_kind='ping'")[0]["c"] == 3
    assert rows(db, "select min(hit) h from calls where call_kind='ping'")[0]["h"] == 1
    assert rows(db, "select prefix_label p from runs")[0]["p"] == "tiny"
    from coffee_break_tax.run import build_trials, parse_args
    cfg = Config.load()
    trials = build_trials(cfg, parse_args(["--tiny"]), tiny=True)
    kinds = {(t.model, t.variant) for t in trials}
    assert ("opus", "long_ttl") in kinds and ("sol", "long_ttl") in kinds and ("opus", "keepalive") in kinds
    assert ("neon", "default") in kinds and ("neon", "keepalive") in kinds
    assert all(t.ping_interval_s == 20.0 for t in trials if t.variant == "keepalive")
    assert all(t.n_pings(4) == 1 for t in trials if t.variant == "keepalive")
