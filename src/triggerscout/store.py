"""Persistence layer — SQLite-backed store for signals, results, and caches.

Responsibilities:
- Content-hash-based dedup: skip already-processed signals.
- Persist ScoredSignal results as JSONL and in SQLite.
- Cache compiled trigger matchers across runs.
- Cache scored results so re-runs are cheap.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from triggerscout.models import ScoredSignal

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_signals (
    content_hash TEXT PRIMARY KEY,
    signal_id    TEXT NOT NULL,
    result_json  TEXT NOT NULL,
    processed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS trigger_cache (
    cache_key    TEXT PRIMARY KEY,
    matcher_json TEXT NOT NULL,
    cached_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class SignalStore:
    """SQLite-backed store for processed signals and trigger compiler cache.

    Parameters
    ----------
    db_path:
        Path to the SQLite database file.  Created if absent.
    results_jsonl:
        Path to the JSONL output file for CRM-ready records.
    """

    def __init__(
        self,
        db_path: str | Path = "results/triggerscout.db",
        results_jsonl: str | Path = "results/scored_signals.jsonl",
    ) -> None:
        self._db_path = Path(db_path)
        self._results_jsonl = Path(results_jsonl)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._results_jsonl.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path))
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ── Dedup ─────────────────────────────────────────────────────────────────

    def is_processed(self, content_hash: str) -> bool:
        """Return True if a signal with this content hash was already processed."""
        row = self._conn.execute(
            "SELECT 1 FROM processed_signals WHERE content_hash = ?",
            (content_hash,),
        ).fetchone()
        return row is not None

    def save_result(self, scored: ScoredSignal, content_hash: str) -> None:
        """Persist a ScoredSignal result and mark its hash as processed."""
        result_json = json.dumps(scored.model_dump(mode="json"))
        self._conn.execute(
            """INSERT OR REPLACE INTO processed_signals
               (content_hash, signal_id, result_json)
               VALUES (?, ?, ?)""",
            (content_hash, scored.signal.id, result_json),
        )
        self._conn.commit()
        # Append CRM-ready record to JSONL
        with self._results_jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(scored.to_crm_dict()) + "\n")
        logger.debug("Saved result: signal=%s", scored.signal.id)

    def load_result(self, content_hash: str) -> ScoredSignal | None:
        """Load a previously processed ScoredSignal by content hash."""
        row = self._conn.execute(
            "SELECT result_json FROM processed_signals WHERE content_hash = ?",
            (content_hash,),
        ).fetchone()
        if not row:
            return None
        return ScoredSignal.model_validate_json(row[0])

    # ── Trigger compiler cache ────────────────────────────────────────────────

    def load_trigger_cache(self) -> dict[str, Any]:
        """Return all cached compiled trigger matchers as {cache_key: matcher}."""
        rows = self._conn.execute(
            "SELECT cache_key, matcher_json FROM trigger_cache"
        ).fetchall()
        return {row[0]: json.loads(row[1]) for row in rows}

    def save_trigger_cache(self, cache: dict[str, Any]) -> None:
        """Persist compiled trigger matchers to the DB."""
        for key, matcher in cache.items():
            self._conn.execute(
                "INSERT OR REPLACE INTO trigger_cache (cache_key, matcher_json) VALUES (?, ?)",
                (key, json.dumps(matcher)),
            )
        self._conn.commit()

    # ── Bulk read ─────────────────────────────────────────────────────────────

    def load_all_results(self) -> list[ScoredSignal]:
        """Load all processed ScoredSignals from the DB, sorted by score desc."""
        rows = self._conn.execute(
            "SELECT result_json FROM processed_signals ORDER BY processed_at DESC"
        ).fetchall()
        results = []
        for row in rows:
            try:
                results.append(ScoredSignal.model_validate_json(row[0]))
            except Exception as exc:
                logger.warning("Failed to deserialize result: %s", exc)
        return results

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    def __enter__(self) -> "SignalStore":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()
