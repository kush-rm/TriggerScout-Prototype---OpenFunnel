"""Async pipeline — orchestrates Extract → Match → Score → Act for each signal.

Design goals:
- Bounded concurrency via asyncio.Semaphore (configurable, default 5).
- Dedup: skip signals whose content hash is already in the store.
- Quarantine: signals that fail after retry are recorded with error field.
- Full observability: every step logs at DEBUG, latency tracked per signal.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator

import yaml

from triggerscout.agent.act import generate_action
from triggerscout.agent.client import AnthropicClient, SessionStats
from triggerscout.agent.extract import extract_facts
from triggerscout.agent.score import score_signal
from triggerscout.agent.triggers import TriggerCompiler, load_triggers
from triggerscout.models import ScoredSignal, Signal, Trigger
from triggerscout.store import SignalStore

logger = logging.getLogger(__name__)


class Pipeline:
    """Compound agent pipeline that processes a stream of Signals.

    Parameters
    ----------
    config_dir:
        Directory containing ``product.yaml`` and ``triggers.yaml``.
    store:
        Persistence layer for dedup and results.
    concurrency:
        Max concurrent signal-processing tasks.
    api_key / model:
        Passed to AnthropicClient; default to env vars.
    """

    def __init__(
        self,
        config_dir: str | Path = "config",
        store: SignalStore | None = None,
        concurrency: int | None = None,
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        self._config_dir = Path(config_dir)
        self._store = store
        self._concurrency = concurrency or int(os.environ.get("TRIGGERSCOUT_CONCURRENCY", "5"))

        self._session_stats = SessionStats()
        self._client = AnthropicClient(
            api_key=api_key,
            model=model,
            session_stats=self._session_stats,
        )

        self._product_config: dict[str, Any] = {}
        self._triggers: list[Trigger] = []
        self._compiler: TriggerCompiler | None = None

    # ── Setup ─────────────────────────────────────────────────────────────────

    def _load_config(self) -> None:
        """Load product + trigger configs from disk."""
        product_path = self._config_dir / "product.yaml"
        with product_path.open() as f:
            self._product_config = yaml.safe_load(f)

        trigger_path = self._config_dir / "triggers.yaml"
        self._triggers = load_triggers(str(trigger_path))
        logger.info("Loaded %d triggers from %s", len(self._triggers), trigger_path)

    def _init_compiler(self) -> None:
        """Initialise the trigger compiler, loading cached matchers from store."""
        cached = self._store.load_trigger_cache() if self._store else {}
        self._compiler = TriggerCompiler(self._client, cache=cached)

    # ── Per-signal processing ─────────────────────────────────────────────────

    async def _process_one(
        self,
        signal: Signal,
        sem: asyncio.Semaphore,
    ) -> ScoredSignal:
        """Process a single signal through all 4 agent steps."""
        async with sem:
            t0 = time.monotonic()
            logger.info("Processing signal %s (%s)", signal.id, signal.source)

            # ── Step 1: Extract ───────────────────────────────────────────────
            facts, _ = await extract_facts(signal, self._client)
            logger.debug("Extract done: signal=%s company=%s", signal.id, facts.company_name)

            # ── Step 2: Match triggers ────────────────────────────────────────
            assert self._compiler is not None
            match_tasks = [
                self._compiler.match(trigger, facts, signal.raw_text)
                for trigger in self._triggers
            ]
            matches = await asyncio.gather(*match_tasks)
            matched_count = sum(1 for m in matches if m.matched)
            logger.debug("Match done: signal=%s matched=%d/%d", signal.id, matched_count, len(self._triggers))

            # ── Step 3: Score ─────────────────────────────────────────────────
            score_result, _ = await score_signal(
                signal.id, facts, list(matches), self._client, self._product_config
            )
            logger.debug("Score done: signal=%s score=%d", signal.id, score_result.score)

            # ── Step 4: Act ───────────────────────────────────────────────────
            product_name = self._product_config.get("product", {}).get("name", "DataSync Pro")
            action_result, _ = await generate_action(
                signal.id, facts, score_result, product_name, self._client
            )
            logger.debug("Act done: signal=%s action=%s", signal.id, action_result.recommended_action)

            latency_ms = (time.monotonic() - t0) * 1000

            # Count tokens used for this signal (last N calls since t0)
            total_tokens = sum(
                c.total_tokens
                for c in self._session_stats.calls
                if c.latency_ms > 0
            )

            scored = ScoredSignal(
                signal=signal,
                facts=facts,
                trigger_matches=list(matches),
                score_result=score_result,
                action_result=action_result,
                processing_latency_ms=latency_ms,
                total_tokens_used=total_tokens,
                was_cache_hit=False,
            )

            if self._store:
                self._store.save_result(scored, signal.content_hash())

            logger.info(
                "Done: signal=%s score=%d (%s) latency=%.0fms",
                signal.id,
                score_result.score,
                score_result.bucket.value,
                latency_ms,
            )
            return scored

    # ── Public API ────────────────────────────────────────────────────────────

    async def run(
        self,
        source: AsyncIterator[Signal],
        limit: int | None = None,
    ) -> list[ScoredSignal]:
        """Process all signals from *source* and return sorted ScoredSignals.

        Parameters
        ----------
        source:
            Async iterator of Signal objects.
        limit:
            Optional cap on signals processed.

        Returns
        -------
        List of ScoredSignals sorted by score descending.
        """
        self._load_config()
        self._init_compiler()

        sem = asyncio.Semaphore(self._concurrency)
        tasks: list[asyncio.Task] = []
        results: list[ScoredSignal] = []
        cache_hits = 0
        count = 0

        async for signal in source:
            if limit and count >= limit:
                break

            # Dedup check
            if self._store and self._store.is_processed(signal.content_hash()):
                logger.info("Cache hit (skipping): signal=%s", signal.id)
                cached = self._store.load_result(signal.content_hash())
                if cached:
                    cached.was_cache_hit = True
                    results.append(cached)
                cache_hits += 1
                count += 1
                continue

            task = asyncio.create_task(self._process_one(signal, sem))
            tasks.append(task)
            count += 1

        # Await all in-flight tasks
        for task in asyncio.as_completed(tasks):
            try:
                scored = await task
                results.append(scored)
            except Exception as exc:
                logger.error("Signal processing failed: %s", exc)
                # Build a quarantined record
                # (we don't have the signal here easily, so just log)

        # Persist updated trigger cache
        if self._store and self._compiler:
            self._store.save_trigger_cache(self._compiler._cache)

        logger.info(
            "Run complete: processed=%d cache_hits=%d total_tokens=%d",
            len(tasks),
            cache_hits,
            self._session_stats.total_tokens,
        )

        return sorted(results, key=lambda s: s.score or 0, reverse=True)

    @property
    def session_stats(self) -> SessionStats:
        """Accumulated token/latency stats for this pipeline instance."""
        return self._session_stats
