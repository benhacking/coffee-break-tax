"""GPT-6.2 Sol via the OpenAI Responses API.

Cache setup: prompt_cache_options.mode = "explicit" with ONE prompt_cache_breakpoint at the end of the
developer message that holds the whole prefix. The prefix is a developer message at the start of `input`,
never the top-level `instructions` field (on GPT-6.2 models `instructions` is appended after `input`
and billed as uncached on every request). The question is a separate user message after the breakpoint.
"""
from __future__ import annotations

from typing import Any

from ..schema import CallRequest, NormUsage, dumps, get
from .base import Provider, salted_prefix


class OpenAIProvider(Provider):
    def ttl_for(self, variant: str) -> str:
        r = self.cfg["request"]
        return r["long_ttl"] if variant == "long_ttl" else r["default_ttl"]

    def build_kwargs(self, req: CallRequest, *, prewarm: bool = False) -> dict:
        r = self.cfg["request"]
        dev = {
            "role": "developer",
            "content": [{
                "type": "input_text",
                "text": salted_prefix(req.salt, req.prefix_body),
                "prompt_cache_breakpoint": {"mode": "explicit"},
            }],
        }
        options = {"mode": r["cache_mode"], "ttl": self.ttl_for(req.variant)}
        kwargs: dict = {
            "model": self.model_id,
            "input": [dev] if prewarm else [dev, {"role": "user", "content": req.question}],
            "reasoning": {"effort": r["reasoning_effort"]},
            "prompt_cache_options": options,
            "store": bool(r.get("store", False)),
        }
        if prewarm:
            options["prewarm"] = True
        elif req.kind == "ping":
            kwargs["max_output_tokens"] = int(self.cfg["keepalive"]["tiny_max_output_tokens"])
        else:
            kwargs["max_output_tokens"] = int(r["max_output_tokens"])
        return kwargs

    async def _send(self, req: CallRequest):
        prewarm = req.kind == "ping" and self.cfg["keepalive"]["mode"] == "prewarm"
        kwargs = self.build_kwargs(req, prewarm=prewarm)
        resp = await self.client.responses.create(**kwargs)
        settings = {k: v for k, v in kwargs.items() if k != "input"}
        settings["prefix_message_role"] = "developer"
        settings["prefix_chars"] = len(kwargs["input"][0]["content"][0]["text"])
        text = get(resp, "output_text", "") or ""
        return resp, settings, text, get(resp, "status")

    def raw_usage_of(self, resp: Any) -> Any:
        return get(resp, "usage", {})

    def normalise(self, u: Any) -> NormUsage:
        d = get(u, "input_tokens_details", {})
        total_in = int(get(u, "input_tokens", 0))
        cached = int(get(d, "cached_tokens", 0))
        written = int(get(d, "cache_write_tokens", 0))
        wd = get(d, "cache_write_tokens_details", None)
        short = int(get(wd, "ttl_30m_tokens", 0)) if wd else 0
        long_ = int(get(wd, "ttl_12h_tokens", 0)) if wd else 0
        warnings = []
        if wd is None and written:
            short = written
            warnings.append("cache_write_tokens_details missing; all writes priced as 30m")
        elif short + long_ != written:
            warnings.append(f"write parts ({short}+{long_}) != cache_write_tokens ({written})")
        ordinary = total_in - cached - written
        if ordinary < 0:
            warnings.append("cached + written exceeds input_tokens; clamped uncached to 0")
            ordinary = 0
        od = get(u, "output_tokens_details", {})
        reasoning = get(od, "reasoning_tokens", None)
        return NormUsage(
            cache_write_tokens=written, cache_write_short=short, cache_write_long=long_,
            cache_read_tokens=cached, uncached_input_tokens=ordinary,
            output_tokens=int(get(u, "output_tokens", 0)),  # OpenAI convention: includes reasoning tokens
            thinking_tokens=int(reasoning) if reasoning is not None else None,
            raw_usage_json=dumps(u), warnings=warnings,
        )
