"""Provider adapter base class and shared helpers."""
from __future__ import annotations

import abc
import os
import time
from typing import Any

from ..schema import CallRequest, CallResult


def salted_prefix(salt: str, prefix_body: str) -> str:
    """The salt goes at the very START so that parallel trials never share a cache entry."""
    return f"[trial-salt: {salt}]\n{prefix_body}"


def redact(text: str) -> str:
    """Remove any API key values that appear in a string (for logs and DB error fields)."""
    out = str(text)
    for env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        val = os.environ.get(env)
        if val and len(val) >= 8:
            out = out.replace(val, f"<{env} redacted>")
    return out


def status_code_of(exc: BaseException) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    return code if isinstance(code, int) else None


class Provider(abc.ABC):
    """One adapter per model. Builds the request, calls the API, normalises usage."""

    def __init__(self, model_key: str, model_cfg: dict, hit_min_fraction: float, client: Any) -> None:
        self.model_key = model_key
        self.cfg = model_cfg
        self.hit_min_fraction = hit_min_fraction
        self.client = client
        self.model_id: str = model_cfg["model_id"]

    @abc.abstractmethod
    async def _send(self, req: CallRequest) -> tuple[Any, dict, str, str | None]:
        """Return (raw_response, request_settings_for_log, text, stop_reason)."""

    @abc.abstractmethod
    def normalise(self, raw_usage: Any) -> Any:
        """Turn the provider usage object into a NormUsage (without the hit flag)."""

    @abc.abstractmethod
    def raw_usage_of(self, resp: Any) -> Any:
        ...

    async def call(self, req: CallRequest) -> CallResult:
        t0 = time.monotonic()
        resp, settings, text, stop = await self._send(req)
        latency = time.monotonic() - t0
        usage = self.normalise(self.raw_usage_of(resp)).finalize(self.hit_min_fraction)
        return CallResult(usage=usage, request_settings=settings, text=text, stop_reason=stop,
                          latency_s=latency, model_id=self.model_id)

    def max_output_tokens(self) -> int:
        r = self.cfg["request"]
        return int(r.get("max_tokens") or r.get("max_output_tokens"))
