"""Run the REAL SDK clients against an in-process fake HTTP transport.

No network and no keys. This proves the installed SDKs accept the exact keyword arguments the adapters send,
serialise them into the JSON bodies we expect, and parse the usage fields we read.
"""
import asyncio
import json

try:
    import httpx2 as httpx  # the SDKs in this release depend on httpx2
except ImportError:  # older SDKs use httpx
    import httpx
import pytest

from coffee_break_tax.config import Config
from coffee_break_tax.schema import CallRequest

CFG = Config.load()
HIT = CFG.experiment["hit_min_fraction"]
REQ = CallRequest(kind="write", salt="abc123def456", prefix_body="BODY " * 100, question="Reply with the single word OK.", variant="long_ttl")


def run_with(handler, make_provider):
    seen = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), json.loads(request.content or b"{}")))
        return handler(request)

    p = make_provider(httpx.AsyncClient(transport=httpx.MockTransport(wrapped)))
    res = asyncio.run(p.call(REQ))
    return res, seen


def test_anthropic_sdk_roundtrip():
    anthropic = pytest.importorskip("anthropic")
    from coffee_break_tax.providers.anthropic_provider import AnthropicProvider

    body = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": "end_turn",
            "stop_sequence": None, "content": [{"type": "text", "text": "OK"}],
            "usage": {"input_tokens": 12, "cache_creation_input_tokens": 9000, "cache_read_input_tokens": 0, "output_tokens": 6,
                      "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 9000}}}
    res, seen = run_with(lambda r: httpx.Response(200, json=body),
                         lambda hc: AnthropicProvider("opus", CFG.models["opus"], HIT,
                                                      anthropic.AsyncAnthropic(api_key="test-key", http_client=hc, max_retries=0)))
    url, sent = seen[0]
    assert url.endswith("/v1/messages")
    assert sent["output_config"] == {"effort": "low"} and sent["max_tokens"] == 300
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert res.usage.cache_write_long == 9000 and res.usage.output_tokens == 6 and res.text == "OK"


def test_openai_sdk_roundtrip():
    openai = pytest.importorskip("openai")
    from coffee_break_tax.providers.openai_provider import OpenAIProvider

    body = {"id": "resp_1", "object": "response", "created_at": 1, "status": "completed", "model": "gpt-6.2-sol", "output": [],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 9020, "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 9000,
                                                                      "cache_write_tokens_details": {"ttl_30m_tokens": 0, "ttl_12h_tokens": 9000}},
                      "output_tokens": 7, "output_tokens_details": {"reasoning_tokens": 2}, "total_tokens": 9027}}
    res, seen = run_with(lambda r: httpx.Response(200, json=body),
                         lambda hc: OpenAIProvider("sol", CFG.models["sol"], HIT,
                                                   openai.AsyncOpenAI(api_key="test-key", http_client=hc, max_retries=0)))
    url, sent = seen[0]
    assert url.endswith("/responses")
    assert sent["prompt_cache_options"] == {"mode": "explicit", "ttl": "12h"}
    assert sent["input"][0]["role"] == "developer" and "instructions" not in sent
    assert sent["input"][0]["content"][0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert sent["reasoning"] == {"effort": "low"} and sent["max_output_tokens"] == 300 and sent["store"] is False
    assert res.usage.cache_write_long == 9000 and res.usage.uncached_input_tokens == 20 and res.usage.thinking_tokens == 2


def test_gemini_sdk_roundtrip():
    genai = pytest.importorskip("google.genai")
    from google.genai import types

    from coffee_break_tax.providers.gemini_provider import GeminiProvider

    body = {"id": "int_1", "status": "completed", "model": "gemini-4-neon", "role": "model", "steps": [],
            "usage": {"total_input_tokens": 9020, "total_cached_tokens": 6950, "total_output_tokens": 3,
                      "total_thought_tokens": 11, "total_tokens": 9034}}

    def make(hc):
        client = genai.Client(api_key="test-key", http_options=types.HttpOptions(httpx_async_client=hc, base_url="https://fake.invalid"))
        return GeminiProvider("neon", CFG.models["neon"], HIT, client)

    res, seen = run_with(lambda r: httpx.Response(200, json=body), make)
    url, sent = seen[0]
    assert "interactions" in url
    assert sent["model"] == "gemini-4-neon" and sent["generation_config"]["thinking_level"] == "low"
    assert sent["system_instruction"].startswith("[trial-salt: abc123def456]")
    assert "cached_content" not in sent
    assert res.usage.cache_read_tokens == 6950 and res.usage.uncached_input_tokens == 2070 and res.usage.output_tokens == 14
