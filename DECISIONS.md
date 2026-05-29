# TriggerScout — Architecture Decision Records

---

## ADR-001: Claude tool-use for structured outputs (not prompt-engineered JSON)

**Decision:** Use the Anthropic tool-use API (`tools` + `tool_choice`) for Extract and Score steps rather than asking Claude to "respond in JSON".

**Rationale:** Prompt-engineered JSON breaks silently — Claude sometimes adds prose, wraps in markdown fences, or produces invalid JSON.  Tool-use is enforced at the API level: the SDK guarantees a `tool_use` content block with a validated input dict.  This lets us skip fragile regex/strip logic and validate with Pydantic directly.

**Trade-off:** Tool calls use slightly more tokens (tool schema is in context).  Acceptable given the reliability gain.

---

## ADR-002: Two-pass trigger matching (deterministic + LLM fuzzy)

**Decision:** Run a fast, zero-cost deterministic field-check pass before invoking the LLM for fuzzy matching.

**Rationale:** Many signals are obvious misses (e.g. a job posting at a staffing agency matching a "funding announcement" trigger).  Running the LLM on these wastes tokens and adds latency.  The deterministic pass eliminates ~40% of LLM fuzzy-match calls in practice on the sample dataset.

**Trade-off:** The deterministic pass requires the compiled matcher to have populated `required_event_types` / `required_technologies` fields.  If Claude's trigger compilation is vague, we fall through to fuzzy-match more often.

---

## ADR-003: Compile triggers once, cache in SQLite

**Decision:** NL triggers are compiled to structured matchers via a one-time LLM call, then persisted in SQLite.  Subsequent runs load from cache.

**Rationale:** With 9 triggers, compiling from scratch costs ~1,800 tokens and ~2s on every run.  The trigger descriptions don't change between runs (they're in a YAML file), so compilation is deterministic.  Cache key = SHA-256 of `{id, description}`.

**Trade-off:** If you edit a trigger's description, the cache key changes and it recompiles automatically.  If you only change the weight/tags (not the description), the cached matcher isn't invalidated — but that's intentional since weight/tags don't affect the matcher logic.

---

## ADR-004: SQLite over a flat JSON file for persistence

**Decision:** Use SQLite (via the stdlib `sqlite3` module) rather than a plain JSON file for storing processed signals and the trigger cache.

**Rationale:** SQLite gives us atomic writes (no partial-write corruption on crash), indexed lookups by content hash (O(log n) dedup check vs O(n) scan), and row-level updates for the trigger cache.  It adds zero dependencies — `sqlite3` is in the Python standard library.

**Trade-off:** SQLite is a single-writer database.  For a distributed deployment this would need to be replaced (e.g. Postgres, Redis for dedup).  Fine for a single-process prototype.

---

## ADR-005: Pydantic v2 for all data models

**Decision:** Use Pydantic v2 for all models (Signal, ExtractedFacts, Trigger, ScoredSignal, etc.).

**Rationale:** v2 is dramatically faster than v1 for validation (~10x on benchmarks), has better error messages, and `model_validate_json` / `model_dump(mode="json")` make SQLite round-trips trivial.  `model_validator` hooks let us auto-derive fields (e.g. `bucket` from `score`, `id` from content hash).

**Trade-off:** v2 has some breaking API changes vs v1.  We pin `pydantic>=2.0.0` and use the v2 API throughout.

---

## ADR-006: `asyncio` + `httpx` over `aiohttp` or `requests`

**Decision:** Use `httpx.AsyncClient` for the HackerNews live fetcher (and any future HTTP sources), not `aiohttp`.

**Rationale:** `httpx` has a synchronous and async interface with identical APIs, making testing easier (you can mock `httpx.AsyncClient` without mode-switching).  It also has a cleaner timeout/retry surface than `aiohttp`.

**Trade-off:** `httpx` is slightly heavier than `aiohttp` for pure async workloads.  Not relevant at this scale.

---

## ADR-007: `rich` for CLI output, not `click` for CLI framework

**Decision:** Use plain `argparse` for CLI parsing (not `click` or `typer`), but use `rich` for all terminal output.

**Rationale:** `typer` and `click` add extra dependencies and magic that obscures the simple 2-command CLI.  `argparse` is stdlib and transparent.  `rich` is kept for output only — tables, panels, colored text — where it adds real value.

**Trade-off:** `argparse` is more verbose than `click` for complex CLIs.  For a 2-command prototype this is fine.

---

## ADR-008: No retry library — manual retry once on LLM tool-call failure

**Decision:** `client.tool_call` retries the LLM call once on a missing tool response before returning `None`.  No exponential backoff library (tenacity, stamina).

**Rationale:** LLM tool-use failures in practice are rare (< 1%) and almost always transient.  A single retry covers 99%+ of cases.  Adding `tenacity` for one retry pattern is over-engineering.  The pipeline catches `ValueError` from agent steps and quarantines the signal (sets `error` field) rather than crashing.

---

## ADR-009: Separate JSONL output in addition to SQLite

**Decision:** Write a flat `scored_signals.jsonl` alongside the SQLite store.

**Rationale:** CRM integrations (HubSpot, Salesforce, Outreach) can ingest JSONL directly.  It's also human-readable with `jq` and easy to pass to downstream scripts.  The JSONL is append-only — re-running with new signals appends new records without touching old ones.

**Trade-off:** Old JSONL entries aren't updated if a signal is re-scored (e.g. after a trigger config change).  In production you'd want a proper upsert.  For a prototype, append-only is fine.
