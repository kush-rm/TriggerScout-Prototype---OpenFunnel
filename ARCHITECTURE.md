# TriggerScout — Architecture

## Pipeline overview

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                        SIGNAL SOURCES (pluggable)                            │
│  ┌─────────────────┐      ┌──────────────────────────────────────────────┐   │
│  │  SampleSource   │      │  HackerNewsSource  (live, optional flag)     │   │
│  │  (JSONL, local) │      │  Firebase REST API → "Who is Hiring" thread  │   │
│  └────────┬────────┘      └──────────────────────┬───────────────────────┘   │
│           │                                       │                           │
│           └───────────────────┬───────────────────┘                           │
│                               ↓  Signal objects (async generator)             │
└───────────────────────────────┼──────────────────────────────────────────────┘
                                │
                                ↓
┌──────────────────────────────────────────────────────────────────────────────┐
│                     PIPELINE ORCHESTRATOR  (pipeline.py)                     │
│                                                                              │
│  ┌──────────────────────────────────────────────────────────────────────┐   │
│  │  Dedup check (content hash → SQLite)                                  │   │
│  │  Cache hit? → return stored ScoredSignal directly                     │   │
│  └──────────────────────────────────────────────────────────────────────┘   │
│                                                                              │
│  asyncio.Semaphore(N) — N concurrent signal-processing coroutines            │
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────┐    │
│  │  COMPOUND AGENT (per signal)                                         │    │
│  │                                                                      │    │
│  │  ┌──────────────┐   ┌──────────────┐   ┌──────────────┐   ┌──────┐ │    │
│  │  │  1. EXTRACT  │ → │  2. MATCH    │ → │  3. SCORE    │ → │  4.  │ │    │
│  │  │              │   │              │   │              │   │  ACT │ │    │
│  │  │ Claude       │   │ Deterministic│   │ Claude       │   │      │ │    │
│  │  │ tool-use     │   │ field checks │   │ tool-use     │   │      │ │    │
│  │  │              │   │ + LLM fuzzy  │   │ 0–100 score  │   │      │ │    │
│  │  │ ExtractedFacts│   │ TriggerMatch │   │ + rationale  │   │      │ │    │
│  │  └──────────────┘   └──────────────┘   └──────────────┘   └──────┘ │    │
│  └─────────────────────────────────────────────────────────────────────┘    │
└──────────────────────────────────────────────────────────────────────────────┘
                                │
                                ↓
┌──────────────────────────────────────────────────────────────────────────────┐
│                           OUTPUT LAYER                                        │
│                                                                              │
│  ┌────────────────────────────┐    ┌───────────────────────────────────┐    │
│  │  SQLite store              │    │  scored_signals.jsonl             │    │
│  │  (dedup + full objects)    │    │  (CRM-ready flat records)         │    │
│  └────────────────────────────┘    └───────────────────────────────────┘    │
│                                                                              │
│  ┌──────────────────────────────────┐    ┌──────────────────────────┐       │
│  │  CLI: ranked table (rich)        │    │  Streamlit dashboard     │       │
│  └──────────────────────────────────┘    └──────────────────────────┘       │
└──────────────────────────────────────────────────────────────────────────────┘
```

## Data flow

1. **Signal ingestion** — sources emit `Signal` objects (id, raw_text, source, type, url).  Sources are async generators so large datasets stream without buffering.

2. **Dedup** — before any LLM call, the pipeline checks a SHA-256 content hash against SQLite.  Already-processed signals return immediately from cache (zero tokens).

3. **Extract (Step 1)** — Claude is called with a tool schema that defines the exact fields to extract (company, role, technologies, funding stage, recency, etc.).  Tool-use forces structured JSON output validated by Pydantic.

4. **Match (Step 2)** — each active trigger is matched against the extracted facts in two passes:
   - *Deterministic*: field checks (event type, funding stage, tech list) that can rule signals out with zero LLM cost.
   - *LLM fuzzy*: only invoked when deterministic is inconclusive.  Uses a separate small tool-use call with a yes/no judgment question compiled from the trigger.
   - Compiled trigger matchers are cached in SQLite and reused across runs.

5. **Score (Step 3)** — Claude scores the signal 0–100 considering ICP fit, signal strength, and recency.  The full ICP config is injected in the system prompt.  Output is a typed `ScoreResult` with rationale + sub-notes.

6. **Act (Step 4)** — Claude generates a recommended action and a 2-line personalised outreach angle referencing the specific trigger that fired.

7. **Output** — results sorted by score descending; appended to `scored_signals.jsonl` in CRM-ready flat format; full `ScoredSignal` objects persisted in SQLite for the dashboard.

## Why async + bounded concurrency

- LLM calls are I/O-bound (network latency dominates).  Running them serially wastes wall time.
- `asyncio.Semaphore` prevents thundering-herd on the API — default concurrency is 5, tunable via `TRIGGERSCOUT_CONCURRENCY`.
- Each signal's 4 agent steps run sequentially (data dependency), but multiple signals run concurrently.

## Why caching at two levels

- **Content-hash dedup** (SQLite): re-running on the same dataset costs zero tokens after the first run.  Only genuinely new signals incur LLM cost.
- **Trigger compiler cache** (SQLite): compiling an NL trigger to a structured matcher costs ~200 tokens.  With 9 triggers, that's ~1,800 tokens saved on every re-run.

## Models used

All calls go to `claude-sonnet-4-6` (configurable via `ANTHROPIC_MODEL`).  Token usage and estimated cost are tracked per call in `SessionStats` and printed in the run summary.

## Config-driven design

`config/product.yaml` contains the ICP description and `config/triggers.yaml` contains all NL triggers.  No ICP logic lives in code — you can completely repurpose TriggerScout for a different product by editing two YAML files.
