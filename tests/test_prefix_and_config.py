import hashlib
from pathlib import Path

import pytest
import yaml

from coffee_break_tax.config import Config
from coffee_break_tax.planner import make_trials
from coffee_break_tax.pricing import Pricer
from coffee_break_tax.providers.base import redact, salted_prefix
from coffee_break_tax.schema import NormUsage

ROOT = Path(__file__).resolve().parents[1]


def test_committed_prefix_hashes_match_files():
    cfg = Config.load()
    hashes = cfg.prefix_hashes()
    for label in ("full", "tiny"):
        text = cfg.read_text(cfg.experiment["prefix"][label])
        assert hashlib.sha256(text.encode()).hexdigest() == hashes[label]


def test_prefix_is_about_50k_tokens_and_tiny_clears_every_minimum():
    cfg = Config.load()
    full = len(cfg.read_text(cfg.experiment["prefix"]["full"])) / cfg.experiment["chars_per_token_expected"]
    tiny = len(cfg.read_text(cfg.experiment["prefix"]["tiny"])) / cfg.experiment["chars_per_token_worst"]
    assert 45_000 < full < 56_000
    assert tiny > max(m["cache"]["min_prefix_tokens"] for m in cfg.models.values())  # even at the pessimistic ratio


def test_salt_goes_first_and_trials_get_unique_salts():
    assert salted_prefix("deadbeef0000", "BODY").startswith("[trial-salt: deadbeef0000]\nBODY")
    cfg = Config.load()
    trials = make_trials(cfg, ["opus", "sol", "neon"], [0, 2, 4], 3, True)
    assert len({t.salt for t in trials}) == len(trials)
    assert len({t.trial_id for t in trials}) == len(trials)


def test_prices_come_from_config_not_code():
    cfg = Config.load()
    p = Pricer(cfg.prices)
    u = NormUsage(uncached_input_tokens=1_000_000)
    base = p.cost("opus", u).total
    assert base == cfg.prices["models"]["opus"]["input"]
    cfg.prices["models"]["opus"]["input"] = 123.0
    assert Pricer(cfg.prices).cost("opus", u).total == 123.0


def test_every_model_has_price_sources_and_as_of():
    cfg = Config.load()
    assert cfg.prices["as_of"] == "2026-12-02"
    for k in cfg.models:
        assert all(u.startswith("https://") for u in cfg.prices["models"][k]["source_urls"])


def test_config_validation_catches_missing_price(tmp_path):
    d = tmp_path / "cfg"
    d.mkdir()
    for n in ("models.yaml", "prices.yaml", "experiment.yaml"):
        (d / n).write_text((ROOT / "config" / n).read_text())
    prices = yaml.safe_load((d / "prices.yaml").read_text())
    del prices["models"]["neon"]["cache_read"]
    (d / "prices.yaml").write_text(yaml.safe_dump(prices))
    with pytest.raises(ValueError):
        Config.load(d)


def test_no_api_keys_in_repo_and_redaction(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-1234567890abcdef")
    assert "sk-ant-test" not in redact("boom sk-ant-test-1234567890abcdef boom")
    for p in list(ROOT.glob("coffee_break_tax/**/*.py")) + list(ROOT.glob("config/*.yaml")):
        t = p.read_text()
        assert "sk-ant-" not in t and "sk-proj-" not in t and "AIza" not in t, p
