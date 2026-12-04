"""Shared data types: the one normalised usage schema every provider adapter must produce."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class NormUsage:
    """Provider usage, normalised. Token counts are per call.

    cache_write_tokens      tokens billed at a cache-write rate (Anthropic and OpenAI only)
    cache_write_short       part of the writes with the short lifetime (Opus 5 min, Sol 30 min)
    cache_write_long        part of the writes with the long lifetime (Opus 1 h, Sol 12 h)
    cache_read_tokens       tokens billed at the cached-read rate
    uncached_input_tokens   input tokens billed at the normal input rate
    output_tokens           billed output, INCLUDING thinking or reasoning tokens
    thinking_tokens         informational: the thinking/reasoning part of output_tokens (None if not reported)
    """

    cache_write_tokens: int = 0
    cache_write_short: int = 0
    cache_write_long: int = 0
    cache_read_tokens: int = 0
    uncached_input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: Optional[int] = None
    hit: bool = False
    raw_usage_json: str = "{}"
    warnings: list = field(default_factory=list)

    @property
    def total_input_tokens(self) -> int:
        return self.cache_write_tokens + self.cache_read_tokens + self.uncached_input_tokens

    def finalize(self, hit_min_fraction: float) -> "NormUsage":
        """A call is a 'hit' if cached reads are a meaningful share of its input."""
        total = self.total_input_tokens
        self.hit = bool(total > 0 and self.cache_read_tokens >= hit_min_fraction * total and self.cache_read_tokens > 0)
        return self


@dataclass
class CallRequest:
    kind: str                 # "write" (call 1), "test" (call 2) or "ping" (keep-alive)
    salt: str                 # unique per trial, placed at the very start of the prefix
    prefix_body: str          # system prompt + code chunk, WITHOUT the salt
    question: str
    variant: str              # "default", "long_ttl" or "keepalive"


@dataclass
class CallResult:
    usage: NormUsage
    request_settings: dict
    text: str = ""
    stop_reason: Optional[str] = None
    latency_s: float = 0.0
    model_id: str = ""


def to_dict(obj: Any) -> Any:
    """Turn an SDK response object (pydantic model, dict, or simple object) into plain JSON data."""
    if obj is None or isinstance(obj, (int, float, str, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_dict(v) for v in obj]
    if hasattr(obj, "model_dump"):
        try:
            return to_dict(obj.model_dump(mode="json"))
        except Exception:  # pragma: no cover - defensive
            pass
    if hasattr(obj, "__dict__"):
        return {k: to_dict(v) for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)


def get(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field from a dict or an attribute object, treating None as missing."""
    if obj is None:
        return default
    val = obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)
    return default if val is None else val


def dumps(obj: Any) -> str:
    return json.dumps(to_dict(obj), sort_keys=True, separators=(",", ":"))
