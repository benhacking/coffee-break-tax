"""The request each adapter builds: cache setup, thinking limits, salt placement."""
import asyncio

from coffee_break_tax.schema import CallRequest

from helpers import mock_provider

BODY = "SYSTEM PROMPT\n" + ("def f(x):\n    return x + 1\n" * 4000)


def req(kind="write", variant="default", salt="abc123def456", q="Reply with the single word OK."):
    return CallRequest(kind=kind, salt=salt, prefix_body=BODY, question=q, variant=variant)


def test_opus_request_shape():
    cfg, clock, p = mock_provider("opus")
    asyncio.run(p.call(req()))
    kw = p.client.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_config"] == {"effort": "low"}
    assert kw["max_tokens"] == 300
    assert "thinking" not in kw                      # thinking cannot be disabled on Opus 5.5, so never send type=disabled
    block = kw["system"][0]
    assert block["cache_control"] == {"type": "ephemeral"}
    assert block["text"].startswith("[trial-salt: abc123def456]\n")   # salt at the very START
    assert kw["messages"] == [{"role": "user", "content": "Reply with the single word OK."}]


def test_opus_long_ttl_and_ping():
    cfg, clock, p = mock_provider("opus")
    asyncio.run(p.call(req(variant="long_ttl")))
    assert p.client.calls[-1]["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    asyncio.run(p.call(req(kind="ping", variant="keepalive")))
    ping = p.client.calls[-1]
    assert ping["max_tokens"] == 0 and ping["output_config"] == {"effort": "low"}
    assert ping["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_opus_ping_falls_back_when_zero_tokens_rejected():
    cfg, clock, p = mock_provider("opus", reject_zero_tokens=True)
    asyncio.run(p.call(req()))
    res = asyncio.run(p.call(req(kind="ping", variant="keepalive")))
    assert [c["max_tokens"] for c in p.client.calls] == [300, 0, 16]
    assert res.usage.cache_read_tokens > 0
    asyncio.run(p.call(req(kind="ping", variant="keepalive")))
    assert p.client.calls[-1]["max_tokens"] == 16    # remembers the rejection, no second wasted 400


def test_sol_request_shape():
    cfg, clock, p = mock_provider("sol")
    asyncio.run(p.call(req()))
    kw = p.client.calls[0]
    assert kw["model"] == "gpt-6.2-sol"
    assert "instructions" not in kw                  # prefix must NOT be top-level instructions
    dev = kw["input"][0]
    assert dev["role"] == "developer"
    block = dev["content"][0]
    assert block["prompt_cache_breakpoint"] == {"mode": "explicit"}
    assert block["text"].startswith("[trial-salt: abc123def456]\n")
    assert kw["input"][1] == {"role": "user", "content": "Reply with the single word OK."}   # question after the breakpoint
    assert kw["prompt_cache_options"] == {"mode": "explicit", "ttl": "30m"}
    assert kw["reasoning"] == {"effort": "low"} and kw["max_output_tokens"] == 300 and kw["store"] is False


def test_sol_long_ttl_and_tiny_ping():
    cfg, clock, p = mock_provider("sol")
    asyncio.run(p.call(req(variant="long_ttl")))
    assert p.client.calls[-1]["prompt_cache_options"]["ttl"] == "12h"
    asyncio.run(p.call(req(kind="ping", variant="keepalive")))
    assert p.client.calls[-1]["max_output_tokens"] == 16


def test_neon_request_shape():
    cfg, clock, p = mock_provider("neon")
    asyncio.run(p.call(req()))
    kw = p.client.calls[0]
    assert kw["model"] == "gemini-4-neon"
    assert "cached_content" not in kw                # explicit caching is not supported
    assert kw["generation_config"]["thinking_level"] == "low"
    assert kw["system_instruction"].startswith("[trial-salt: abc123def456]\n")
    assert kw["input"] == "Reply with the single word OK."
    assert kw["store"] is False


def test_different_salts_do_not_share_a_cache():
    cfg, clock, p = mock_provider("opus")
    asyncio.run(p.call(req(salt="aaaaaaaaaaaa")))
    r = asyncio.run(p.call(req(salt="bbbbbbbbbbbb")))
    assert r.usage.cache_read_tokens == 0 and r.usage.cache_write_tokens > 0
    r = asyncio.run(p.call(req(salt="bbbbbbbbbbbb")))
    assert r.usage.hit is True
