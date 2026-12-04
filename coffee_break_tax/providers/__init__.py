"""Provider adapters. build_provider() makes a real one from env keys, mock.py makes simulated ones."""
from __future__ import annotations

import os

from .base import Provider, redact, salted_prefix  # noqa: F401


class MissingKeyError(RuntimeError):
    pass


def build_provider(model_key: str, model_cfg: dict, hit_min_fraction: float) -> Provider:
    """Create a real provider. Keys come from environment variables only and are never printed."""
    env = model_cfg["api_key_env"]
    key = os.environ.get(env)
    if not key:
        raise MissingKeyError(f"{env} is not set (needed for {model_cfg['label']})")
    kind = model_cfg["provider"]
    if kind == "anthropic":
        import anthropic

        from .anthropic_provider import AnthropicProvider
        client = anthropic.AsyncAnthropic(api_key=key, max_retries=3, timeout=180.0)
        return AnthropicProvider(model_key, model_cfg, hit_min_fraction, client)
    if kind == "openai":
        import openai

        from .openai_provider import OpenAIProvider
        client = openai.AsyncOpenAI(api_key=key, max_retries=3, timeout=180.0)
        return OpenAIProvider(model_key, model_cfg, hit_min_fraction, client)
    if kind == "gemini":
        from google import genai

        from .gemini_provider import GeminiProvider
        client = genai.Client(api_key=key)
        return GeminiProvider(model_key, model_cfg, hit_min_fraction, client)
    raise ValueError(f"unknown provider {kind}")
