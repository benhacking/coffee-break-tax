"""Build the list of trials and estimate cost, all from config. No network.

Expected cost uses the documented cache rules where they exist (Opus 5 min / 1 h, Sol 30 min / 12 h) and a
CONSERVATIVE assumption for Neon (documented as best effort, so every gap above 0 is assumed to be a miss).
Worst case assumes every call is a full cache write at the dearest write rate and uses the worst-case token estimate.
"""
from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass

from .config import Config

M = 1_000_000.0
QUESTION_TOKENS = 12


@dataclass
class Trial:
    trial_id: str
    model: str
    variant: str          # default, long_ttl, keepalive
    gap_minutes: float
    repeat_index: int
    salt: str
    ping_interval_s: float | None = None

    def n_pings(self, interval_minutes: float, min_lead_s: float = 30.0) -> int:
        if self.variant != "keepalive":
            return 0
        interval_s = self.ping_interval_s if self.ping_interval_s else interval_minutes * 60
        n, gap_s = 0, self.gap_minutes * 60
        while (n + 1) * interval_s < gap_s - min_lead_s:
            n += 1
        return n


def make_trials(cfg: Config, models: list[str], gaps: list[float], repeats: int, keepalive: bool,
                variants_filter: list[str] | None = None, rng_hex=None) -> list[Trial]:
    n = cfg.experiment["salt_chars"]
    rng_hex = rng_hex or (lambda: uuid.uuid4().hex[:n])
    trials: list[Trial] = []
    for m in models:
        variants = list(cfg.models[m]["variants"])
        if keepalive:
            variants.append("keepalive")
        if variants_filter:
            variants = [v for v in variants if v in variants_filter]
        for v, g, r in itertools.product(variants, gaps, range(1, repeats + 1)):
            trials.append(Trial(trial_id=f"{m}-{v}-g{g:g}-r{r}-{rng_hex()[:6]}", model=m, variant=v,
                                gap_minutes=g, repeat_index=r, salt=rng_hex()))
    # Longest gaps launch first so the whole run finishes about (longest gap + launch stagger) after it starts.
    trials.sort(key=lambda t: (-t.gap_minutes, t.model, t.variant, t.repeat_index))
    return trials


def _rates(cfg: Config, model: str, variant: str) -> dict:
    r = cfg.prices["models"][model]
    long_ = variant == "long_ttl"
    return {"in": r["input"], "write": r["cache_write_long"] if long_ else r["cache_write_short"],
            "read": r["cache_read"], "out": r["output"]}


def _ttl_minutes(cfg: Config, model: str, variant: str) -> float | None:
    c = cfg.models[model]["cache"]
    return c["long_ttl_minutes"] if variant == "long_ttl" else c["default_ttl_minutes"]


def _max_out(cfg: Config, model: str) -> int:
    r = cfg.models[model]["request"]
    return int(r.get("max_tokens") or r.get("max_output_tokens"))


def expected_call_cost(cfg: Config, model: str, variant: str, hit: bool, prefix_tokens: float, out_tokens: float) -> float:
    r = _rates(cfg, model, variant)
    if hit:
        return (prefix_tokens * r["read"] + QUESTION_TOKENS * r["in"] + out_tokens * r["out"]) / M
    write = r["write"] if cfg.models[model]["provider"] != "gemini" else r["in"]
    return (prefix_tokens * write + QUESTION_TOKENS * r["in"] + out_tokens * r["out"]) / M


def worst_call_cost(cfg: Config, model: str, variant: str, prefix_tokens_worst: float) -> float:
    """Every call a full write at the dearest rate, plus the full output cap."""
    r = _rates(cfg, model, variant)
    prices = cfg.prices["models"][model]
    dearest = max(r["write"], r["in"], prices["cache_write_long"] if variant == "long_ttl" else 0.0)
    return (prefix_tokens_worst * dearest + QUESTION_TOKENS * r["in"] + _max_out(cfg, model) * r["out"]) / M


def expected_trial_cost(cfg: Config, t: Trial, prefix_tokens: float, out_tokens: float = 30.0) -> float:
    model_cfg = cfg.models[t.model]
    variant_rates = "default" if t.variant == "keepalive" else t.variant
    ttl = _ttl_minutes(cfg, t.model, variant_rates)
    cost = expected_call_cost(cfg, t.model, variant_rates, False, prefix_tokens, out_tokens)  # call 1 writes
    interval = (t.ping_interval_s / 60.0) if t.ping_interval_s else model_cfg["keepalive"]["interval_minutes"]
    n_pings = t.n_pings(model_cfg["keepalive"]["interval_minutes"])
    pings_keep_alive = t.variant == "keepalive" and ttl is not None and interval < ttl
    for _ in range(n_pings):
        cost += expected_call_cost(cfg, t.model, variant_rates, pings_keep_alive, prefix_tokens, 2.0)
    if ttl is None:  # Neon: lifetime unknown. Be conservative: miss at every gap above 0.
        hit = t.gap_minutes == 0
    elif t.variant == "keepalive":
        hit = pings_keep_alive or t.gap_minutes < ttl
    else:
        hit = t.gap_minutes < ttl
    return cost + expected_call_cost(cfg, t.model, variant_rates, hit, prefix_tokens, out_tokens)


def worst_trial_cost(cfg: Config, t: Trial, prefix_tokens_worst: float) -> float:
    v = "default" if t.variant == "keepalive" else t.variant
    n_calls = 2 + t.n_pings(cfg.models[t.model]["keepalive"]["interval_minutes"])
    return n_calls * worst_call_cost(cfg, t.model, v, prefix_tokens_worst)


def plan_costs(cfg: Config, trials: list[Trial], prefix_chars: int) -> dict:
    exp_tok = prefix_chars / cfg.experiment["chars_per_token_expected"]
    worst_tok = prefix_chars / cfg.experiment["chars_per_token_worst"]
    by_model: dict[str, dict] = {}
    for t in trials:
        d = by_model.setdefault(t.model, {"trials": 0, "expected": 0.0, "worst": 0.0})
        d["trials"] += 1
        d["expected"] += expected_trial_cost(cfg, t, exp_tok)
        d["worst"] += worst_trial_cost(cfg, t, worst_tok)
    return {"by_model": by_model,
            "expected_total": sum(d["expected"] for d in by_model.values()),
            "worst_total": sum(d["worst"] for d in by_model.values()),
            "prefix_tokens_expected": exp_tok, "prefix_tokens_worst": worst_tok}
