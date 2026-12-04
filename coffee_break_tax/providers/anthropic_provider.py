"""Claude Opus 5.5 via the Anthropic Messages API.

Cache setup: explicit cache_control breakpoint on the system block that holds the whole prefix.
The question sits in the user message, after the breakpoint, so it is never cached.
Thinking cannot be disabled on Opus 5.5, so output_config.effort is set to low and max_tokens is capped.
"""
from __future__ import annotations

from typing import Any

from ..schema import CallRequest, NormUsage, dumps, get
from .base import Provider, salted_prefix, status_code_of


class AnthropicProvider(Provider):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self._ping_zero_rejected = False  # set if max_tokens=0 gets a 400, then we use the fallback

    def cache_control(self, variant: str) -> dict:
        cc: dict = {"type": "ephemeral"}
        if variant == "long_ttl":
            cc["ttl"] = self.cfg["request"]["long_ttl"]  # "1h"
        return cc

    def build_kwargs(self, req: CallRequest, *, zero_tokens: bool = False) -> dict:
        r = self.cfg["request"]
        system = [{
            "type": "text",
            "text": salted_prefix(req.salt, req.prefix_body),
            "cache_control": self.cache_control(req.variant),
        }]
        if zero_tokens:
            max_tokens, content = 0, "warmup"
        elif req.kind == "ping":
            max_tokens, content = int(self.cfg["keepalive"]["fallback_max_tokens"]), req.question
        else:
            max_tokens, content = int(r["max_tokens"]), req.question
        return {
            "model": self.model_id,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": r["effort"]},
        }

    async def _send(self, req: CallRequest):
        use_zero = req.kind == "ping" and self.cfg["keepalive"]["mode"] == "max_tokens_0" and not self._ping_zero_rejected
        kwargs = self.build_kwargs(req, zero_tokens=use_zero)
        try:
            resp = await self.client.messages.create(**kwargs)
        except Exception as exc:  # noqa: BLE001
            if use_zero and status_code_of(exc) == 400:
                # Unverified for Opus 5.5 (adaptive thinking is always on). Fall back to a tiny real request.
                self._ping_zero_rejected = True
                kwargs = self.build_kwargs(req, zero_tokens=False)
                resp = await self.client.messages.create(**kwargs)
            else:
                raise
        text = "".join(get(b, "text", "") for b in (get(resp, "content", []) or []) if get(b, "type") == "text")
        settings = {k: v for k, v in kwargs.items() if k != "system"}
        settings["system_cache_control"] = kwargs["system"][0]["cache_control"]
        settings["system_prefix_chars"] = len(kwargs["system"][0]["text"])
        return resp, settings, text, get(resp, "stop_reason")

    def raw_usage_of(self, resp: Any) -> Any:
        return get(resp, "usage", {})

    def normalise(self, u: Any) -> NormUsage:
        created = int(get(u, "cache_creation_input_tokens", 0))
        read = int(get(u, "cache_read_input_tokens", 0))
        plain = int(get(u, "input_tokens", 0))
        detail = get(u, "cache_creation", None)
        short = int(get(detail, "ephemeral_5m_input_tokens", 0)) if detail else 0
        long_ = int(get(detail, "ephemeral_1h_input_tokens", 0)) if detail else 0
        warnings = []
        if detail is None and created:
            short = created  # no TTL breakdown reported: assume the short lifetime
            warnings.append("cache_creation breakdown missing; all writes priced as 5m")
        elif short + long_ != created:
            warnings.append(f"cache_creation parts ({short}+{long_}) != cache_creation_input_tokens ({created})")
        return NormUsage(
            cache_write_tokens=created, cache_write_short=short, cache_write_long=long_,
            cache_read_tokens=read, uncached_input_tokens=plain,
            output_tokens=int(get(u, "output_tokens", 0)),  # includes thinking
            thinking_tokens=None, raw_usage_json=dumps(u), warnings=warnings,
        )
