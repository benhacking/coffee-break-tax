"""Fake SDK clients for --dry-run and the unit tests. No network, no cost.

The fakes return objects shaped like the real SDK responses, so the REAL adapters (request building and
usage normalisation) run unchanged in a dry run. Only the network call is replaced.

Cache behaviour in the fakes is SIMULATED, not measured. Opus and Sol follow the documented rules
(Opus 5 min or 1 h, refreshed on read; Sol 30 min minimum with some extra retention and occasional routing
misses). Neon's lifetime is not documented, so the fake invents a random 20 to 60 minute lifetime.
Everything produced from these fakes must be labelled MOCK DATA.
"""
from __future__ import annotations

import hashlib
import random
from typing import Any

from ..clock import Clock
from ..schema import to_dict
from .anthropic_provider import AnthropicProvider
from .base import Provider
from .gemini_provider import GeminiProvider
from .openai_provider import OpenAIProvider


class AD(dict):
    """A dict that also allows attribute access and model_dump(), like an SDK response."""

    def __getattr__(self, name: str) -> Any:
        try:
            v = self[name]
        except KeyError as e:
            raise AttributeError(name) from e
        return AD(v) if isinstance(v, dict) and not isinstance(v, AD) else v

    def model_dump(self, **_: Any) -> dict:
        return to_dict(dict(self))


class FakeAPIError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _tokens(text: str, chars_per_token: float = 3.5) -> int:
    return max(1, round(len(text) / chars_per_token))


def _key(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


class _NS:
    """Namespace helper so fake.messages.create(...) style attribute chains work."""


class FakeAnthropic:
    def __init__(self, clock: Clock, rng: random.Random, reject_zero_tokens: bool = False) -> None:
        self.clock, self.rng, self.reject_zero = clock, rng, reject_zero_tokens
        self.entries: dict[str, float] = {}  # cache key -> expiry (virtual seconds)
        self.messages = _NS()
        self.messages.create = self._create  # type: ignore[attr-defined]
        self.calls: list[dict] = []

    async def _create(self, **kw: Any) -> AD:
        self.calls.append(kw)
        if kw.get("thinking", {}).get("type") == "disabled":
            raise FakeAPIError(400, "thinking.type.disabled is not supported for this model")
        if "effort" not in kw.get("output_config", {}):
            raise FakeAPIError(400, "mock: output_config.effort must be set in this experiment")
        if kw["max_tokens"] == 0 and self.reject_zero:
            raise FakeAPIError(400, "mock: max_tokens 0 rejected")
        block = kw["system"][0]
        cc = block["cache_control"]
        ttl_s = 3600 if cc.get("ttl") == "1h" else 300
        key = _key(kw["model"], block["text"], kw["output_config"]["effort"])
        n = _tokens(block["text"])
        q = _tokens(kw["messages"][0]["content"], 4)
        now = self.clock.now()
        usage: dict = {"input_tokens": q, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                       "output_tokens": 0, "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}}
        if n >= 512:
            if self.entries.get(key, -1) > now:
                usage["cache_read_input_tokens"] = n
            else:
                usage["cache_creation_input_tokens"] = n
                usage["cache_creation"]["ephemeral_1h_input_tokens" if ttl_s == 3600 else "ephemeral_5m_input_tokens"] = n
            self.entries[key] = now + ttl_s  # reads refresh the lifetime
        else:
            usage["input_tokens"] = n + q
        if kw["max_tokens"] > 0:
            usage["output_tokens"] = self.rng.randint(4, 40)  # a few thinking tokens at low effort
        return AD(content=[AD(type="text", text="OK")] if kw["max_tokens"] else [], stop_reason="end_turn", usage=AD(usage))


class FakeOpenAI:
    def __init__(self, clock: Clock, rng: random.Random, miss_prob: float = 0.02) -> None:
        self.clock, self.rng, self.miss_prob = clock, rng, miss_prob
        self.entries: dict[str, float] = {}
        self.responses = _NS()
        self.responses.create = self._create  # type: ignore[attr-defined]
        self.calls: list[dict] = []

    async def _create(self, **kw: Any) -> AD:
        self.calls.append(kw)
        if kw.get("reasoning", {}).get("effort") == "none":
            raise FakeAPIError(400, "reasoning effort none is rejected")
        if "instructions" in kw:
            raise FakeAPIError(400, "mock: this experiment must not use top-level instructions")
        dev = kw["input"][0]
        assert dev["role"] == "developer"
        block = dev["content"][0]
        assert block["prompt_cache_breakpoint"]["mode"] == "explicit"
        opts = kw["prompt_cache_options"]
        ttl = opts.get("ttl", "30m")
        min_s = 12 * 3600 if ttl == "12h" else 1800
        n = _tokens(block["text"])
        q = _tokens(kw["input"][1]["content"], 4) if len(kw["input"]) > 1 else 0
        key = _key(kw["model"], block["text"])
        now = self.clock.now()
        cached = written = w30 = w12 = 0
        e = self.entries.get(key)
        live = e is not None and e[0] > now
        if n >= 1024:
            if live and self.rng.random() > self.miss_prob:
                cached = n
            else:
                written = n
                if ttl == "12h":
                    w12 = n
                else:
                    w30 = n
            extra = self.rng.uniform(0, 900)  # "may retain longer than the minimum", simulated
            self.entries[key] = (now + min_s + extra, ttl)
        usage = {
            "input_tokens": n + q,
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written,
                                     "cache_write_tokens_details": {"ttl_30m_tokens": w30, "ttl_12h_tokens": w12}},
            "output_tokens": 0 if opts.get("prewarm") else self.rng.randint(3, 30),
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
        return AD(status="completed", output_text="" if opts.get("prewarm") else "OK", usage=AD(usage))


class FakeGemini:
    def __init__(self, clock: Clock, rng: random.Random) -> None:
        self.clock, self.rng = clock, rng
        self.entries: dict[str, float] = {}
        self.aio = _NS()
        self.aio.interactions = _NS()
        self.aio.interactions.create = self._create  # type: ignore[attr-defined]
        self.calls: list[dict] = []

    async def _create(self, **kw: Any) -> AD:
        self.calls.append(kw)
        if "cached_content" in kw:
            raise FakeAPIError(400, "explicit caching is not supported on gemini-4-neon")
        if kw["generation_config"].get("thinking_level") == "minimal":
            raise FakeAPIError(400, "minimal is rejected on Gemini 4")
        text = kw["system_instruction"]
        n = _tokens(text)
        q = _tokens(kw["input"], 4)
        key = _key(kw["model"], text, kw["generation_config"]["thinking_level"])
        now = self.clock.now()
        cached = 0
        if n >= 4096 and self.entries.get(key, -1) > now:
            cached = max(n - 2050, 0)  # documented: trailing 2,050-token window is recomputed
        if n >= 4096:
            self.entries[key] = now + self.rng.uniform(20, 60) * 60  # INVENTED mock lifetime
        thought, out = self.rng.randint(0, 60), self.rng.randint(2, 5)
        usage = {"total_input_tokens": n + q, "total_cached_tokens": cached, "total_output_tokens": out,
                 "total_thought_tokens": thought, "total_tokens": n + q + out + thought}
        return AD(status="completed", output_text="OK", usage=AD(usage))


def build_mock_provider(model_key: str, model_cfg: dict, hit_min_fraction: float, clock: Clock,
                        seed: int = 7, **kw: Any) -> Provider:
    rng = random.Random(f"{seed}-{model_key}")
    kind = model_cfg["provider"]
    if kind == "anthropic":
        return AnthropicProvider(model_key, model_cfg, hit_min_fraction, FakeAnthropic(clock, rng, **kw))
    if kind == "openai":
        return OpenAIProvider(model_key, model_cfg, hit_min_fraction, FakeOpenAI(clock, rng, **kw))
    if kind == "gemini":
        return GeminiProvider(model_key, model_cfg, hit_min_fraction, FakeGemini(clock, rng, **kw))
    raise ValueError(kind)
