# The coffee-break tax: data and code

The data and code behind the article **[The coffee-break tax](https://www.benhacking.com/writing/the-coffee-break-tax)**.

The article asks one question: if you pause between two messages to an AI model, does the provider keep its prompt cache, and what does the follow-up cost if it does not?

## What was tested

Three models, through each provider's own API with nothing in between:

| Model | Model ID | API |
|---|---|---|
| Claude Opus 5.5 | `claude-opus-5-5` | Anthropic Messages |
| GPT-6.2 Sol | `gpt-6.2-sol` | OpenAI Responses |
| Gemini 4 Neon | `gemini-4-neon` | Gemini Interactions |

One trial is two calls:

1. Send a 177,730 character prompt (a coding-assistant system prompt followed by real open-source code) with the question "Reply with the single word OK."
2. Wait.
3. Send the same prompt with the question "Reply with the single word DONE.", and read the usage figures the API returns to see whether the prompt was read from the cache, and what the call cost.

Each trial puts a random salt line in front of the prompt, so trials cannot warm each other's caches. Each pause length was run 3 times. Costs are the returned token counts multiplied by the published prices in `config/prices.yaml`.

Claude and OpenAI were tested with pauses of 0, 2, 4, 6, 10, 20, 31 and 45 minutes, each with the provider's default cache and with its longer paid cache (1 hour on Claude, 12 hours on OpenAI). Gemini was tested two ways: as separate requests like the other two, and in Google's stored conversation mode, with pauses from 0 seconds to 5 minutes.

## What was found

| | Cache kept | Cache discarded | Follow-up cost, kept | Follow-up cost, discarded |
|---|---|---|---|---|
| Claude Opus 5.5, default cache | 0, 2, 4 min (9 of 9 trials) | 6 to 45 min (0 of 15) | $0.0117 | $0.2893 |
| GPT-6.2 Sol, default cache | 0 to 20 min (18 of 18) | 31, 45 min (0 of 6) | $0.0038 | $0.0928 |
| Gemini 4 Neon, separate requests | never (0 of 6 at full prompt size) | 0 and 2 min | none | $0.1324 |
| Gemini 4 Neon, stored conversation mode | 0 to 45 s (12 of 12), then 2 of 3 at 60 s, 1 of 3 at 90 s and at 120 s | 3 and 5 min (0 of 6) | $0.0129 | $0.1322 |

With the longer paid cache, Claude and OpenAI kept the cache in every trial (24 of 24 each).

The article has the charts and the discussion. Every number in it comes from the files here.

## Read this before using the numbers

- **One account, one day.** Everything was run on 3 December 2026, from one account per provider, with 3 trials per data point.
- **Prices are as published on 2 December 2026.** Prices and cache rules change.
- These are costs for one pause on one prompt size. They are not a monthly bill.
- The Gemini account was newly created, and Google's service was overloaded for a few hours that day. The Gemini results deserve a repeat before anyone treats them as settled.
- Tools that manage caching for you, such as coding agents, may behave differently from the raw APIs.

## What each file is

```
coffee_break_tax/          the test harness (Python)
  providers/               one adapter per provider: builds the request, reads the usage figures
  run.py, runner.py        command line and the trial loop
  planner.py, budget.py    cost estimate before a run, and the hard spending cap
  pricing.py               token counts to dollars, from config/prices.yaml
  analysis.py              summary CSVs and a chart from a results database
config/
  models.yaml              model IDs, request settings, documented cache lifetimes
  prices.yaml              prices used, with source links and the date read
  experiment.yaml          pause lengths, repeats, questions
prefix/                    the test prompt and how it was built (see prefix/README.md)
scripts/
  build_prefix.py          builds the test prompt
  estimate_budget.py       prints the cost estimate
  neon_diag.py             Gemini: six request shapes, to find which ones are cached
  neon_diag2.py            Gemini: stored conversation mode at chosen pauses
  export_chart_data.py     results files -> the numbers behind the article's charts (writes blog/chart_data.json)
  make_blog_charts.py      earlier matplotlib charts; export_chart_data.py uses its loaders
tests/                     unit tests, no network needed
results/
  real/                    run real-20261203T153840Z-ac43: Claude and OpenAI, 96 trials, 192 calls, 0 errors
    results.sqlite         one row per call, with the provider's raw usage figures
    calls_export.csv       the same calls, with each cost split into its parts
    trials.csv             one row per trial
    summary_by_gap.csv     one row per model, cache type and pause length
  neon_check/              run real-20261203T151427Z-d48b: Gemini, separate requests, full prompt, 6 trials
  neon_diag/               Gemini diagnostic rounds, one JSON line per call (see below)
  measured_tokens_per_char.json   characters per token measured on each model in the smoke test
docs/
  HARNESS.md               the harness's full documentation, written before the runs
  VERIFICATION.md          which provider facts were checked against the documentation, and where
```

### The Gemini diagnostic files

| File in `results/neon_diag/` | What it holds |
|---|---|
| `neon_diag_20261203T152013Z.jsonl` | six request shapes, small prompt (about 10,000 tokens) |
| `neon_diag2_20261203T183822Z.jsonl` | a round cut short by timeouts and 503 errors from Google |
| `neon_diag2_20261203T191129Z.jsonl` | the same tests one call at a time, small prompt, including stored conversation mode at 0, 2 and 6 minutes |
| `neon_diag2_20261203T195048Z.jsonl` | stored conversation mode, small prompt, 15 to 90 s |
| `neon_diag2_20261203T201133Z.jsonl` | stored conversation mode, full prompt, 0, 30, 60 and 120 s (used in the article) |
| `neon_diag2_20261203T202426Z.jsonl` | stored conversation mode, full prompt, 15, 45 and 90 s (used in the article) |
| `neon_diag2_20261203T214415Z.jsonl` | stored conversation mode, full prompt, 180 and 300 s (used in the article) |

The article's stored conversation results are the 27 full-prompt trials in the last three files. Its "0 of 24" for separate requests is the 6 full-prompt trials in `neon_check/` plus 18 small-prompt follow-ups in the first three files (tests A, B, C, F, `A_delay` and `G_tail`, leaving out calls that returned an error).

In the data, the column `hit` (or `cached`) is 1 when the cache was kept and 0 when it was discarded.

## How to run it

You need Python 3 (these runs used 3.15) and your own API keys. A real run spends real money on your accounts.

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q                              # unit tests, no network, no cost
python -m coffee_break_tax.run --dry-run         # the whole experiment against mock providers, no cost
```

Keys are read from environment variables only. Set them in your shell, not in a file:

```bash
export ANTHROPIC_API_KEY=your-anthropic-key
export OPENAI_API_KEY=your-openai-key
export GEMINI_API_KEY=your-gemini-key
```

```bash
python -m coffee_break_tax.run --plan --repeats 3                 # cost estimate only
python -m coffee_break_tax.run --tiny --budget-usd 2              # smoke test, small prompt
python -m coffee_break_tax.run --models opus,sol --repeats 3 --budget-usd 60    # the main run, about 45 minutes
python -m coffee_break_tax.analysis --run-id latest
```

`--budget-usd` is a hard cap: the runner will not send a call that could pass it. The main run here cost $30.17. `docs/HARNESS.md` explains every option.

The Gemini stored conversation rounds:

```bash
python -u scripts/neon_diag2.py --chars 177730 --d-seconds 0,15,30,45,60,90,120,180,300 --stop-usd 5 --timeout 120 --max-failures 4
```

## How to rebuild the article's numbers

```bash
python scripts/export_chart_data.py --run-id real-20261203T153840Z-ac43    # writes blog/chart_data.json from results/
```

This needs nothing but Python and this repository. It writes one JSON file holding every number the article's charts use.

## Licences

- **Code** (everything except the items below): MIT, see `LICENSE`.
- **Data** (everything in `results/`): Creative Commons Attribution 4.0 International (CC BY 4.0), see `LICENSE-DATA`. Please credit "Ben Hacking, The coffee-break tax" with a link to the article.
- **CPython source inside the test prompt** (`prefix/code_chunk.txt`, and within `prefix_full.txt` and `prefix_tiny.txt`): Python Software Foundation License, see `prefix/LICENSE-PYTHON.txt` and `prefix/README.md`.
