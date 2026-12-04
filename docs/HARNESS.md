> This is the harness's original documentation, written on 2 December 2026, before the runs. It explains the design and every command in detail. For what was actually run and found, see the [README](../README.md).

# The coffee-break tax

**Question:** when a developer walks away from an AI coding session for a few minutes, what does it cost them on the next request, because the provider's prompt cache has expired?

This repo measures that, for three models, on your own accounts, and draws one chart: **extra dollars for one idle pause vs minutes idle**, one line per model and setup.

| Model | API | Caching | Default lifetime |
|-------|-----|---------|------------------|
| Claude Opus 5.5 (`claude-opus-5-5`) | Anthropic Messages | opt in with `cache_control` | 5 minutes (1 hour option) |
| GPT-6.2 Sol (`gpt-6.2-sol`) | OpenAI Responses | on by default, we use explicit breakpoint mode | 30 minute minimum (12 hour option) |
| Gemini 4 Neon (`gemini-4-neon`) | Gemini Interactions | implicit only, nothing to configure | not documented, best effort up to 24 hours |

> **Scope caveat.** This measures one account, on one day, for one prompt shape, per pause (not per month). Cache rules and prices change. Put the run date on everything you publish. The script is the deliverable, the chart is one snapshot.

Facts about each provider were re-checked against live docs on 2 Dec 2026. See [VERIFICATION.md](VERIFICATION.md) for what is verified, what is not, and what changed from the original brief.

---

## The plan in plain English

1. Build one fixed prompt prefix of about 50,000 tokens: a realistic coding-assistant system prompt plus a real public code chunk (CPython standard library source). It is committed to the repo with its SHA-256 hash, so anyone can check they ran the same bytes.
2. For every trial, add a short random **salt at the very start** of the prefix. Every trial therefore has its own cache entry, and parallel trials cannot warm each other's caches.
3. **Call 1** sends the prefix and a trivial question ("Reply with the single word OK."). This writes the cache.
4. Wait for the **gap**: 0 (control), 2, 4, 6, 10, 20, 31 or 45 minutes.
5. **Call 2** sends the same prefix and a different trivial question ("Reply with the single word DONE."). Read the usage fields to see whether the prefix was read from the cache (cheap) or rewritten (expensive).
6. Repeat 3 to 5 times per cell, price every call from `config/prices.yaml`, and store one row per call in SQLite.
7. All trials run in parallel with asyncio, so the whole run takes about 50 to 55 minutes, not hours.

**Variants** (per model):

| Variant | Opus 5.5 | Sol | Neon |
|---------|----------|-----|------|
| `default` | 5 minute cache | 30 minute cache | implicit cache |
| `long_ttl` | 1 hour cache (`ttl: "1h"`) | 12 hour cache (`prompt_cache_options.ttl: "12h"`) | not available, explicit caching is unsupported |
| `keepalive` (off by default, `--keepalive`) | cheap request every 4 minutes during the gap | same | same, but Google says this is not guaranteed to help |

**What the chart shows.** For each model, the reference is an uninterrupted default session (gap 0). *Pause cost* is the full cost of a session with one idle gap (call 1, any pings, call 2) minus that reference. For `long_ttl` and `keepalive` it includes the cost of the fix itself (a dearer write, or the pings), so every line is the real price of one pause under that setup. A second panel shows the cache hit rate on call 2.

---

## Quick start

```bash
cd coffee-break-tax
python3 -m venv venv_cbt && source venv_cbt/bin/activate
pip install -r requirements-dev.txt

python -m pytest -q                                      # unit tests, no network
python -m coffee_break_tax.run --dry-run --keepalive     # whole experiment on mock providers, no network, no cost
python -m coffee_break_tax.run --dry-run --tiny          # rehearse the smoke test and its report on mocks
python -m coffee_break_tax.analysis --db results/mock/results.sqlite   # sample chart, labelled MOCK DATA
python -m coffee_break_tax.run --plan --repeats 5        # print the cost estimate only
python scripts/estimate_budget.py                        # estimate by model and variant, 3 and 5 repeats
```

### Run order for the real experiment

```bash
export ANTHROPIC_API_KEY=...   # keys come from the environment only. They are never read from files or printed.
export OPENAI_API_KEY=...
export GEMINI_API_KEY=...

# 1. Smoke test. Tiny prefix, about 6,500 tokens, one repeat, gaps 0 and 1 minute. Expected cost under $0.50, takes about 2 minutes.
python -m coffee_break_tax.run --tiny --budget-usd 2
#    Read the "Tiny run report". It must say the zero-gap controls hit and the pings read the cache. Fix anything it flags first.

# 2. First real run, 3 repeats, default and long-TTL variants.
python -m coffee_break_tax.run --repeats 3 --budget-usd 70
python -m coffee_break_tax.analysis --run-id latest

# 3. Publication run, 5 repeats, with the keep-alive variant.
python -m coffee_break_tax.run --repeats 5 --keepalive --budget-usd 250
python -m coffee_break_tax.analysis --run-id latest
```

`--budget-usd` is a **hard cap**. Before every call the runner reserves that call's worst-case cost, and it refuses to send the call if the cap could be passed. Before a real run starts it also compares the whole plan's worst case with the cap and refuses to start if the cap is lower (use `--allow-partial` to accept that late trials may be cut short). Real runs without `--budget-usd` are refused.

Useful flags: `--models opus,sol,neon`, `--gaps 0,2,4,6,10,20,31,45`, `--repeats N`, `--variants default,long_ttl,keepalive`, `--db path`.

Outputs land in `results/<mode>/`: `results.sqlite`, `headline_chart.png` (or `headline_chart_MOCK_DATA.png`), `summary_by_gap.csv`, `trials.csv`, and `calls_export.csv` (every call with its cost split into parts so you can check the arithmetic by hand).

---

## Pre-flight checklist

Tick these before the full run.

- [ ] **1. Scope and date.** Read the scope caveat above. The chart footer prints the run date (UTC) and price snapshot date automatically. Your post should say it is one account, one day, per pause.
- [ ] **2. Exact model versions.** `config/models.yaml` pins `claude-opus-5-5`, `gpt-6.2-sol`, `gemini-4-neon`. All three are fixed ids with no date suffix, so the provider can change them behind the id. Record the run date and note any model announcements that week. The exact id sent is stored on every row (`model_id`).
- [ ] **3. Cache setup per provider, and the zero-gap control.**
  - Opus: one `cache_control` breakpoint on the system block that holds the prefix. The question is in the user message after it. `output_config.effort` is `low`, `max_tokens` is capped at 300.
  - Sol: one explicit `prompt_cache_breakpoint` at the end of a **developer** message at the start of `input`, `prompt_cache_options.mode` is `explicit`. Never top-level `instructions` (on GPT-6.2 it is billed uncached every time). `reasoning.effort` is `low`, `max_output_tokens` is 300, `store` is false.
  - Neon: nothing to configure. Prefix in `system_instruction`, question in `input`, `thinking_level` is `low`, `store` is false.
  - The **gap 0 control** sends call 2 straight after call 1. It must be a hit for every model. If it is not, the setup is wrong and every other number is meaningless. The `--tiny` run checks this and prints a PROBLEM line if not.
- [ ] **4. Prefix hash.** `prefix/PREFIX_SHA256.txt` holds the hash of the exact prefix bytes. The runner re-hashes the file on every start and refuses to run on a mismatch. The hash is stored on every row. Rebuild with `python scripts/build_prefix.py` (changes the hash if your Python version differs). Source files and license are listed in `prefix/MANIFEST.json`.
- [ ] **5. Gaps and repeats.** Gaps `0, 2, 4, 6, 10, 20, 31, 45` minutes (`config/experiment.yaml`). 3 to 5 repeats (`--repeats`). 31 minutes sits just past Sol's 30 minute minimum and OpenAI may keep entries longer, hence the 45 minute gap. Do not read one lone miss at 2 minutes as expiry: OpenAI hits depend on which machine your request lands on.
- [ ] **6. Measured fields mapping** (below). Check the tiny run's raw usage in `calls_export.csv` against this table.
- [ ] **7. Pricing links and date.** `config/prices.yaml` has every rate, `source_urls` for each model, and an `as_of` date. Re-open each page on the day you run, confirm the numbers, and update `as_of`. The chart footer prints the links and the date. No price is hard-coded in code (a unit test enforces this).
- [ ] **8. Variants.** `default` and `long_ttl` run by default. Add `--keepalive` for the ping variant. The ping interval is `keepalive.interval_minutes` per model (4). Pings stop 30 seconds before call 2.
- [ ] **9. Optional replay layer (not built).** The synthetic test has one big prompt and one pause. Real agent sessions grow turn by turn. To check the synthetic result against reality, record one real Claude Code or Codex session (the request bodies and the timestamps), replay the same requests through the API with the real pauses, and compare the cost to what this experiment predicts. Treat it as a second, separate post section. Nothing in this repo does it yet.
- [ ] **10. Caveats written down.** Cache rules may change. One account, one day. Per pause, not per month. Neon's lifetime is a measurement, not a documented guarantee. Say what you measured, not what it means for everyone's bill.
- [ ] **11. Budget.** See the estimate below. Pass `--budget-usd` at or above the worst-case figure, or accept `--allow-partial`.
- [ ] **12. Keys and limits.** Three env vars set. Check your tier and spend caps on all three consoles (see "What you need to provide").

### Measured fields mapping

Every provider is normalised into one schema by its adapter (`coffee_break_tax/providers/`). `raw_usage_json` keeps the untouched provider usage on every row so anyone can re-derive the numbers.

| Normalised field | Opus 5.5 (`usage.`) | Sol (`usage.`) | Neon (Interactions `usage.`) |
|------------------|---------------------|----------------|-------------------------------|
| `cache_write_tokens` | `cache_creation_input_tokens` | `input_tokens_details.cache_write_tokens` | always 0 (no write charge, written tokens bill as normal input) |
| `cache_write_short` / `cache_write_long` | `cache_creation.ephemeral_5m_input_tokens` / `ephemeral_1h_input_tokens` | `input_tokens_details.cache_write_tokens_details.ttl_30m_tokens` / `ttl_12h_tokens` | 0 |
| `cache_read_tokens` | `cache_read_input_tokens` | `input_tokens_details.cached_tokens` | `total_cached_tokens` |
| `uncached_input_tokens` | `input_tokens` | `input_tokens - cached_tokens - cache_write_tokens` | `total_input_tokens - total_cached_tokens` (assumes input includes cached, unverified) |
| `output_tokens` (billed, includes thinking) | `output_tokens` | `output_tokens` (reasoning is inside it, unverified convention) | `total_output_tokens + total_thought_tokens` (assumes separate, unverified) |
| `thinking_tokens` (info only) | not reported separately | `output_tokens_details.reasoning_tokens` | `total_thought_tokens` |
| `hit` | `cache_read_tokens >= 25%` of the call's input | same | same |
| `raw_usage_json` | whole `usage` object | whole `usage` object | whole `usage` object |

The 25 percent threshold (`hit_min_fraction`) exists because Gemini always recomputes a trailing 2,050-token window, so a Neon hit never equals the whole prefix.

### Results database

SQLite, `results/<mode>/results.sqlite`. Table `calls` has one row per API call with: `run_id`, `model`, `variant`, `gap_minutes`, `repeat_index`, `started_at`, `cache_write_tokens`, `cache_write_short_tokens`, `cache_write_long_tokens`, `cache_read_tokens`, `uncached_input_tokens`, `output_tokens`, `thinking_tokens`, `hit`, `cost_usd`, `price_snapshot_date`, `raw_usage_json`, plus `trial_id`, `call_kind` (write, test, ping), `call_index`, `actual_gap_seconds`, `prefix_sha256`, `salt`, `latency_s`, `request_settings_json`, `warnings`, `error`, `is_mock`. Tables `runs` and `trials` hold run settings and trial status.

---

## Budget estimate

Prices as of 2026-12-02, prefix about 50,800 tokens (177,730 characters at 3.5 characters per token). Regenerate with `python scripts/estimate_budget.py`.

"Expected" assumes the documented cache lifetimes for Opus and Sol and a pessimistic assumption for Neon (every gap above 0 is a miss, since Google gives no lifetime). "Worst case" assumes every call is a full cache write at the dearest rate with a pessimistic token count and the full output cap, and is what `--budget-usd` is checked against.

| Setup | Repeats | Expected | Worst case |
|-------|---------|----------|------------|
| Opus 5.5 (default + 1h) | 3 | $20.0 | $37.6 |
| Sol (default + 12h) | 3 | $10.2 | $21.6 |
| Neon (default) | 3 | $6.9 | $8.8 |
| **All three, default and long-TTL** | **3** | **$37.1** | **$67.9** |
| Opus 5.5 (default + 1h) | 5 | $33.4 | $62.6 |
| Sol (default + 12h) | 5 | $16.9 | $36.0 |
| Neon (default) | 5 | $11.5 | $14.6 |
| **All three, default and long-TTL** | **5** | **$61.8** | **$113.2** |
| **Adding the keep-alive variant to all three** | 3 | $66.1 total | $146.1 total |
| **Adding the keep-alive variant to all three** | 5 | $110.2 total | $243.5 total |

The keep-alive Neon number is inflated on purpose: it assumes every ping is a full-price miss. If pings hit, Neon keep-alive costs a few dollars. The `--tiny` run costs about $0.40 expected, $0.90 worst case.

> **Thinking-token warning.** Opus 5.5 always thinks and bills thinking as output at $20 per million. Sol bills reasoning at $10, Neon bills thinking at $15. Left alone, a "reply with one word" question can burn far more on thinking than on the answer. This repo sets Opus `effort: low`, Sol `reasoning.effort: low`, Neon `thinking_level: low` (Neon defaults to `high`!), caps output at 300 tokens per call (16 for pings), and asks for a single word. Effort is a signal, not a hard budget, so the cap is the real limit: at worst 300 output tokens cost $0.006 on Opus. Check `thinking_tokens` and `output_tokens` in the tiny run before scaling up. Never raise the caps without re-running the estimate.

Run time: all trials start within a few minutes (launches are staggered 4 seconds apart per model to respect rate limits), the longest gap is 45 minutes, so expect about 50 to 55 minutes end to end.

---

## Holes people will poke, and how this pre-empts them

| Objection | Pre-emption |
|-----------|-------------|
| "Is your prompt realistic?" | Real public code (CPython standard library, listed in `prefix/MANIFEST.json`) plus a realistic coding-assistant system prompt, about 50K tokens. The size and the reason (a typical agent context) are stated in the post. Token counts per provider come from usage fields, not guesses. |
| "One account, one day." | Said up front. The date is printed on the chart. Every cell has 3 to 5 repeats. The script is public so anyone can rerun it on their own account. |
| "Did you set the cache up fairly for each provider?" | Request code is in `providers/`, and the exact settings are stored per call in `request_settings_json`. Opus uses an explicit breakpoint, Sol uses explicit mode with one breakpoint at the end of a developer message, Neon is implicit only. A **zero-gap control** per model proves the cache works at all. |
| "Are the prices current and applied correctly?" | Rates live only in `config/prices.yaml` with source links and an as-of date. `calls_export.csv` splits each call's cost into input, write, read and output parts. A unit test reproduces OpenAI's own worked cost example. |
| "Comparing different default behaviours is unfair." | It is the point. The default lines compare what each provider does out of the box. The `long_ttl` and `keepalive` lines show the fixes separately, with the cost of the fix included. |
| "Opus costs twice what Sol costs." | The chart is in dollars, so list prices are in it. For a price-matched read, compare shapes (when the cost jumps), and see the cache read share: Opus reads are $0.20 per M against $0.10 on Sol. Consider adding Claude Sonnet 5.5 (same $2 / $10 as Sol) as a fourth model by copying a block in `config/models.yaml`. |
| "Real agent sessions grow turn by turn." | This measures one pause on a fixed prefix. The post must say "per pause, not per month". The optional replay layer is the answer to this, and is not built yet. |
| "Parallel runs share a cache." | Each trial has a unique salt at the very start of the prefix. A unit test checks that different salts do not share a cache. |
| "OpenAI misses are random." | Documented: OpenAI hits depend on machine routing, not only on time. Repeats show the pattern. Do not treat one miss as expiry. 31 and 45 minute gaps are there because 30 minutes is only a minimum. |
| "Thinking tokens polluted the cost." | Effort is low on all three, outputs are capped, and the thinking share is reported. Thinking cost should be about the same with or without a gap, so it largely cancels out of the pause cost, and the thinking share is visible in the data. |
| "Neon's cache isn't configurable, so your fix variants are unfair to it." | Correct, and said so. Neon has no `long_ttl`. Its keep-alive line is labelled an experiment, because Google says keep-alives do not guarantee retention. |
| "The cache rules will change next month." | They may. The framing is "how to measure your own tax". The script is the deliverable. |
| "Did you cherry-pick runs?" | Every call is in the SQLite file, including errors. `calls_export.csv` and `raw_usage_json` let anyone recompute. Publish the DB. |

---

## What you need to provide

- Three API keys as environment variables: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` (Gemini must be a **paid tier** project, Neon has no free tier).
- Account tier and spend limits on each console, so rate limits and monthly caps do not cut the run short. About 52K-token calls launched every 4 seconds per model means roughly 0.8M input tokens per minute per model at the start. OpenAI's published Build tier limit for Sol is 1M tokens per minute. Opus and Neon limits are not verified. If you see 429 errors, raise `stagger_seconds` in `config/models.yaml`.
- A decision on the budget cap (see the table), and whether to include the keep-alive variant in the published run.
- A machine that stays awake for about an hour.

## Project layout

```
config/models.yaml        model ids, request settings, cache facts, keep-alive settings
config/prices.yaml        every price, with source URLs and an as-of date
config/experiment.yaml    gaps, repeats, questions, hit threshold
prefix/                   system prompt, code chunk, the exact prefix files, MANIFEST.json, PREFIX_SHA256.txt
coffee_break_tax/         planner, runner, budget cap, DB, analysis, provider adapters, mock providers
scripts/build_prefix.py   rebuilds the prefix files and hashes
scripts/estimate_budget.py  cost estimate by model and variant
tests/                    unit tests (mocked responses, offline SDK round trips, dry runs)
results/mock/             sample output from the dry run, clearly labelled MOCK DATA
```

## About the mock data

`--dry-run` replaces only the network call. The real adapters still build the real request bodies and normalise the usage. The fake provider caches follow the documented rules for Opus (5 minutes or 1 hour, refreshed by reads) and Sol (30 minute minimum plus some invented extra retention and a 2 percent random miss). **Neon's mock lifetime (20 to 60 minutes at random) is invented**, because the real one is undocumented. Nothing from a dry run is a measurement, and every dry-run chart is stamped MOCK DATA.
