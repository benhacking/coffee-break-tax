"""Usage normalisation from mocked provider responses, using the shapes shown in the vendors' docs."""
import json

from coffee_break_tax.config import Config
from coffee_break_tax.pricing import Pricer
from coffee_break_tax.providers.anthropic_provider import AnthropicProvider
from coffee_break_tax.providers.gemini_provider import GeminiProvider
from coffee_break_tax.providers.openai_provider import OpenAIProvider

CFG = Config.load()
HIT = CFG.experiment["hit_min_fraction"]


def anthropic():
    return AnthropicProvider("opus", CFG.models["opus"], HIT, client=None)


def openai():
    return OpenAIProvider("sol", CFG.models["sol"], HIT, client=None)


def gemini():
    return GeminiProvider("neon", CFG.models["neon"], HIT, client=None)


def test_anthropic_write_with_ttl_split():
    # Shape taken from the Anthropic prompt caching docs ("1-hour cache duration" example)
    u = {"input_tokens": 2048, "cache_read_input_tokens": 1800, "cache_creation_input_tokens": 248, "output_tokens": 503,
         "cache_creation": {"ephemeral_5m_input_tokens": 148, "ephemeral_1h_input_tokens": 100}}
    n = anthropic().normalise(u).finalize(HIT)
    assert (n.cache_write_tokens, n.cache_write_short, n.cache_write_long) == (248, 148, 100)
    assert n.cache_read_tokens == 1800 and n.uncached_input_tokens == 2048 and n.output_tokens == 503
    assert n.hit is True
    assert n.total_input_tokens == 248 + 1800 + 2048
    assert json.loads(n.raw_usage_json)["cache_creation"]["ephemeral_1h_input_tokens"] == 100


def test_anthropic_miss_and_missing_breakdown():
    u = {"input_tokens": 10, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 50000, "output_tokens": 5}
    n = anthropic().normalise(u).finalize(HIT)
    assert n.hit is False and n.cache_write_short == 50000 and n.warnings


def test_openai_usage_from_docs_example():
    # Docs example: 12000 input, 4000 cached, 7000 written (3000 at 30m + 4000 at 12h)
    u = {"input_tokens": 12000, "output_tokens": 20,
         "input_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000,
                                  "cache_write_tokens_details": {"ttl_30m_tokens": 3000, "ttl_12h_tokens": 4000}},
         "output_tokens_details": {"reasoning_tokens": 8}}
    n = openai().normalise(u).finalize(HIT)
    assert n.uncached_input_tokens == 1000          # 12000 - 4000 - 7000, as the docs compute it
    assert (n.cache_write_short, n.cache_write_long) == (3000, 4000)
    assert n.thinking_tokens == 8 and n.output_tokens == 20


def test_openai_cost_matches_docs_worked_example():
    # Docs: at $1 input and $0.10 cached, that usage costs (1000 + 4000*0.1 + 3000*1.25 + 4000*2.5)/1e6 = $0.01515 for input
    prices = {"as_of": "x", "models": {"t": {"input": 1.0, "cache_read": 0.1, "cache_write_short": 1.25,
                                             "cache_write_long": 2.5, "output": 0.0, "source_urls": []}}}
    u = {"input_tokens": 12000, "output_tokens": 0,
         "input_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000,
                                  "cache_write_tokens_details": {"ttl_30m_tokens": 3000, "ttl_12h_tokens": 4000}}}
    n = openai().normalise(u)
    assert abs(Pricer(prices).cost("t", n).total - 0.01515) < 1e-9


def test_gemini_interactions_usage():
    u = {"total_input_tokens": 50020, "total_cached_tokens": 47900, "total_output_tokens": 3, "total_thought_tokens": 40,
         "total_tokens": 50063}
    n = gemini().normalise(u).finalize(HIT)
    assert n.cache_read_tokens == 47900 and n.uncached_input_tokens == 2120
    assert n.output_tokens == 43 and n.thinking_tokens == 40      # thinking bills as output
    assert n.cache_write_tokens == 0 and n.hit is True and not n.warnings


def test_gemini_flags_odd_totals():
    u = {"total_input_tokens": 100, "total_cached_tokens": 0, "total_output_tokens": 1, "total_thought_tokens": 5, "total_tokens": 999}
    assert gemini().normalise(u).warnings


def test_hit_threshold():
    n = anthropic().normalise({"input_tokens": 100, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0, "output_tokens": 1})
    assert n.finalize(0.25).hit is False
    assert n.finalize(0.05).hit is True
