"""Gemini 4 Neon via the Gemini API Interactions API (google-genai >= 2.3.0).

Caching is implicit only (explicit caching is not supported on Neon), so there is nothing to configure.
The whole prefix goes in system_instruction, static content first, and the question goes in `input`.
thinking_level must be set explicitly because Neon defaults to "high".
Usage fields (Interactions API): total_input_tokens, total_cached_tokens, total_output_tokens,
total_thought_tokens, total_tokens. NOT usage_metadata.cached_content_token_count (that is generateContent).
"""
from __future__ import annotations

from typing import Any

from ..schema import CallRequest, NormUsage, dumps, get
from .base import Provider, salted_prefix


class GeminiProvider(Provider):
    def build_kwargs(self, req: CallRequest) -> dict:
        r = self.cfg["request"]
        max_out = int(self.cfg["keepalive"]["tiny_max_output_tokens"]) if req.kind == "ping" else int(r["max_output_tokens"])
        return {
            "model": self.model_id,
            "system_instruction": salted_prefix(req.salt, req.prefix_body),
            "input": req.question,
            "generation_config": {"thinking_level": r["thinking_level"], "max_output_tokens": max_out},
            "store": bool(r.get("store", False)),
        }

    async def _send(self, req: CallRequest):
        kwargs = self.build_kwargs(req)
        resp = await self.client.aio.interactions.create(**kwargs)
        settings = {k: v for k, v in kwargs.items() if k not in ("system_instruction", "input")}
        settings["system_instruction_chars"] = len(kwargs["system_instruction"])
        text = get(resp, "output_text", "") or ""
        return resp, settings, text, get(resp, "status")

    def raw_usage_of(self, resp: Any) -> Any:
        return get(resp, "usage", {})

    def normalise(self, u: Any) -> NormUsage:
        total_in = int(get(u, "total_input_tokens", 0))
        cached = int(get(u, "total_cached_tokens", 0))
        out = int(get(u, "total_output_tokens", 0))
        thought = int(get(u, "total_thought_tokens", 0))
        tool_use = int(get(u, "total_tool_use_tokens", 0))
        warnings = []
        # UNVERIFIED: the docs example divides cached by total_input_tokens, so we assume total_input INCLUDES cached.
        if cached > total_in:
            warnings.append("total_cached_tokens > total_input_tokens: assuming input excludes cached")
            total_in = total_in + cached
        reported_total = get(u, "total_tokens", None)
        if reported_total is not None:
            # UNVERIFIED: we assume billed output = output + thought, and total = input + output + thought (+ tool use).
            expected = total_in + out + thought + tool_use
            if int(reported_total) not in (expected, expected - cached):
                warnings.append(f"total_tokens {reported_total} != input+output+thought+tool_use {expected}; check how thoughts are counted")
        if tool_use:
            warnings.append("total_tool_use_tokens non-zero; not priced")
        return NormUsage(
            cache_write_tokens=0, cache_write_short=0, cache_write_long=0,
            cache_read_tokens=cached, uncached_input_tokens=max(total_in - cached, 0),
            output_tokens=out + thought,  # thinking tokens bill at the output rate
            thinking_tokens=thought, raw_usage_json=dumps(u), warnings=warnings,
        )
