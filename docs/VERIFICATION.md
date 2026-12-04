# Verified vs unverified facts

Checked against the live docs on **2 Dec 2026**. "Verified" means I read it on the page named in the Source column
(or confirmed it in the installed SDK source or an offline SDK round trip test). "Unverified" means I could not confirm it
and the code treats it as a thing the `--tiny` run must check.

## Corrections and additions to the brief

| # | Brief said | Live docs say | Impact |
|---|-----------|---------------|--------|
| 1 | Neon minimum prefix not stated | **4,096 tokens** minimum for implicit caching on Gemini 4 Neon | Tiny prompt must clear 4,096 tokens. The tiny prefix is about 6,500 tokens. |
| 2 | Neon cache usage field names to be checked | On the **Interactions API** read `usage.total_cached_tokens` (and `total_input_tokens`, `total_output_tokens`, `total_thought_tokens`, `total_tokens`). `usage_metadata.cached_content_token_count` is the older `generateContent` field. | Adapter uses the Interactions API. |
| 3 | Neon cache lifetime to be checked | **No guaranteed lifetime.** In-memory entries have a "best-effort TTL of up to 24 hours", eviction is unpredictable, and keep-alive requests "do not guarantee" retention. | Neon's lifetime is a measured outcome of this experiment. Keep-alive is an experiment, not a fix. |
| 4 | Neon call from Python to be checked | `from google import genai; client.interactions.create(model="gemini-4-neon", input=..., system_instruction=..., generation_config={"thinking_level": "low"})`. Needs `google-genai >= 2.3.0`. Async: `client.aio.interactions.create`. | Used as is. |
| 5 | Neon thinking levels low/medium/high/xhigh | Confirmed. Neon **defaults to `high`**, so `low` must be set explicitly. `minimal` is rejected on Gemini 4. | Set in config. |
| 6 | Neon trailing window not mentioned | Every Gemini 4 request recomputes a **trailing 2,050-token window** at the normal input rate, so even a perfect hit shows cached tokens a bit below the prefix size. | `hit` is defined as cached tokens being at least 25 percent of input, not "equals the prefix". |
| 7 | Opus keep-alive not specified | Anthropic documents a "pre-warm" request with `max_tokens: 0` (no output billed). It is rejected if extended thinking is enabled. | Used for the Opus ping, with an automatic fallback (see unverified list). |
| 8 | Opus API version | Requests use header `anthropic-version: 2026-10-21`. The SDK sets it. | None. |
| 9 | Sol write/read rates | Also documented as multiples: write 1.25x (30m) or 2.5x (12h) of input, reads 0.05x on GPT-6.2 Sol. Matches the $2.50 / $5 / $0.10 in the brief. Requests above 272K input tokens double input and cache rates. | Not relevant at about 50K. |
| 10 | Sol usage fields | Also reported: `usage.input_tokens_details.cache_write_tokens_details.ttl_30m_tokens` and `ttl_12h_tokens`. `cached_tokens` counts billed reads only and excludes tokens charged as writes. Uncached input = `input_tokens - cached_tokens - cache_write_tokens`. | Adapter uses the split to price writes. |

Everything else in the brief matched the docs.

## Verified

| Item | Source |
|------|--------|
| Opus 5.5 id `claude-opus-5-5`; explicit `cache_control` breakpoints on blocks, or one top-level `cache_control` | https://platform.claude.com/docs/en/build-with-claude/prompt-caching |
| Default 5 minute TTL, `"ttl": "1h"` option, minimum cacheable prompt 512 tokens for Opus 5.5 | same page ("Cache limitations", "1-hour cache duration") |
| A cache read restarts the lifetime ("cache hits and refreshes" are priced at the read rate) | same page (pricing table, "Mixing different TTLs") |
| Opus 5.5 prices per M tokens: input $4, 5m write $5, 1h write $8, read $0.20, output $20 | same page, pricing table (read is 0.05x on Opus 5.5) |
| Usage fields `input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`, `output_tokens`, `cache_creation.ephemeral_5m_input_tokens`, `cache_creation.ephemeral_1h_input_tokens`; total input = read + creation + input | same page ("Tracking cache performance", "1-hour cache duration") |
| Opus 5.5 adaptive thinking is always on, `thinking: {"type":"disabled"}` returns 400, control depth with `output_config.effort` (default `medium`, `low` allowed), `max_tokens` is a hard limit on thinking plus text | https://platform.claude.com/docs/en/build-with-claude/effort and https://platform.claude.com/docs/en/models/opus-5-5/whats-new-opus-5-5 |
| Changing effort or thinking settings between calls can invalidate the cache, so every call in a trial uses identical settings | prompt caching page ("What invalidates the cache") |
| Sol id `gpt-6.2-sol`, Responses API, `prompt_cache_options.mode` `explicit`/`implicit`, `prompt_cache_breakpoint: {"mode":"explicit"}` on an `input_text` block inside a message, `prompt_cache_options.ttl` `"30m"` (default) or `"12h"` | https://developers.openai.com/api/docs/guides/prompt-caching |
| Minimum cacheable prefix 1,024 tokens; 30 minutes is a MINIMUM lifetime and OpenAI may keep entries longer; hits are not guaranteed because entries live on individual machines | same page ("Cache lifetime", "Cache location") |
| On GPT-6.2 models top-level `instructions` is appended after `input` and billed uncached on every request, so the prefix goes in a developer message at the start of `input` | same page |
| A read refreshes the 30 minute coverage | same page ("Overlapping writes and lifetime changes") |
| Sol prices per M tokens: input $2, cached input $0.10, 30m write $2.50, 12h write $5, output $10 | https://developers.openai.com/api/docs/models/gpt-6.2-sol |
| Sol rejects reasoning effort `none`; `low` is used in OpenAI's own GPT-6.2 Sol example | model page and caching guide |
| Sol usage fields `input_tokens`, `input_tokens_details.cached_tokens`, `cache_write_tokens`, `cache_write_tokens_details.{ttl_30m_tokens,ttl_12h_tokens}`, `output_tokens` | caching guide ("Monitor cache performance") and the openai SDK types |
| Neon id `gemini-4-neon`, paid tier only, prices per M tokens: input $3, output $15 (including thinking), cached input $0.15, no storage fee, no cache-write surcharge | https://aistudio.google.com/docs/models/gemini-4-neon and https://ai.google.dev/gemini-api/docs/pricing |
| Neon supports implicit caching only; explicit caching (`cachedContents`, `caches.create`) is not supported | model page, https://aistudio.google.com/docs/whats-new-gemini-4-neon |
| Neon implicit caching minimum 4,096 tokens, 95 percent discount, static content first, `thinking_level` is the first serialised item so changing it busts the whole cache | https://aistudio.google.com/docs/caching |
| Neon in-memory TTL best effort up to 24 hours, unpredictable eviction, keep-alive "does not guarantee" retention | same page ("Implicit caching", "Limitations") |
| Neon usage fields `total_input_tokens`, `total_cached_tokens`, `total_output_tokens`, `total_thought_tokens`, `total_tool_use_tokens`, `total_tokens` | https://aistudio.google.com/docs/tokens and the google-genai 3.6.1 `Usage` type |
| The installed SDKs (anthropic 2.16.0, openai 3.62.2, google-genai 3.6.1) accept the exact arguments the adapters send, put them in the expected JSON body, and parse the usage fields. Checked offline with an in-process fake HTTP transport | `tests/test_real_sdks_offline.py` |

## Unverified (the `--tiny` run is designed to check these)

| Item | What the code does about it |
|------|-----------------------------|
| Whether Opus 5.5 accepts `max_tokens: 0` given that adaptive thinking is always on (the docs only say it is rejected with *extended* thinking `enabled`) | On a 400 the adapter falls back to a 16 token request for all later pings and remembers the rejection. The tiny run shows which path is taken. |
| Whether Sol's `prompt_cache_options.prewarm: true` refreshes an existing entry cheaply (documented only as a way to write a cache without output) | Default Sol ping is a normal 16 token request. `keepalive.mode: prewarm` in `config/models.yaml` is available but untested. |
| Whether Neon's `total_input_tokens` includes the cached tokens | Assumed yes, because the docs example computes cached / total_input. The adapter clamps and records a warning if cached ever exceeds input. |
| Whether Neon's `total_output_tokens` excludes `total_thought_tokens` | Assumed separate (they are listed as separate fields). Billed output is taken as their sum, and a warning is stored if `total_tokens` does not match input + output + thought. |
| Whether the Gemini API (not Vertex) also uses "durable caching" for Neon. The Vertex page says durable caching is on by default for Neon. The Gemini API page only says in-memory, up to 24 hours | Reported as observed. The README flags it as a possible reason Neon looks different. |
| Whether OpenAI's `output_tokens` includes reasoning tokens | Assumed (standard OpenAI convention, and the field is billed at $10 per M). `reasoning_tokens` is stored for reference. |
| Your account rate limits and spend caps for Opus 5.5 and Neon. Sol's published Build tier is 1,000,000 tokens per minute | `stagger_seconds` spaces launches. Raise it if you see 429s. |
| Whether any provider changes cache behaviour after today. Google's Vertex page mentions a "cache control" feature arriving for Hydrogen and later from **12 Jan 2027** | Put the run date on every chart. |
