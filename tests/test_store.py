"""Tests for the SignalStore persistence layer."""

from __future__ import annotations

import pytest
from pathlib import Path

from triggerscout.models import (
    ActionResult,
    ExtractedFacts,
    ScoreResult,
    ScoredSignal,
    Signal,
    TriggerMatch,
)
from triggerscout.store import SignalStore


@pytest.fixture
def store(tmp_path: Path) -> SignalStore:
    """Return a fresh SignalStore backed by a temp directory."""
    return SignalStore(
        db_path=tmp_path / "test.db",
        results_jsonl=tmp_path / "results.jsonl",
    )


@pytest.fixture
def scored_signal() -> ScoredSignal:
    sig = Signal(source="test", raw_text="Acme is hiring a dbt engineer.")
    facts = ExtractedFacts(
        signal_id=sig.id,
        company_name="Acme",
        technologies=["dbt"],
        event_type="job_posting",
        summary="Acme hiring dbt engineer.",
    )
    score = ScoreResult(signal_id=sig.id, score=82, rationale="Strong ICP fit.")
    action = ActionResult(
        signal_id=sig.id,
        recommended_action="Send LinkedIn note today.",
        outreach_angle="Saw your dbt job post.\nDataSync removes the ETL glue.",
    )
    return ScoredSignal(
        signal=sig,
        facts=facts,
        score_result=score,
        action_result=action,
        trigger_matches=[TriggerMatch(trigger_id="t1", matched=True, confidence=0.9)],
    )


# ── Dedup ─────────────────────────────────────────────────────────────────────


def test_is_processed_false_initially(store: SignalStore, scored_signal: ScoredSignal):
    h = scored_signal.signal.content_hash()
    assert store.is_processed(h) is False


def test_save_and_is_processed(store: SignalStore, scored_signal: ScoredSignal):
    h = scored_signal.signal.content_hash()
    store.save_result(scored_signal, h)
    assert store.is_processed(h) is True


def test_load_result(store: SignalStore, scored_signal: ScoredSignal):
    h = scored_signal.signal.content_hash()
    store.save_result(scored_signal, h)
    loaded = store.load_result(h)
    assert loaded is not None
    assert loaded.signal.id == scored_signal.signal.id
    assert loaded.score_result.score == 82


def test_load_result_missing(store: SignalStore):
    assert store.load_result("nonexistent") is None


# ── JSONL output ──────────────────────────────────────────────────────────────


def test_jsonl_written(store: SignalStore, scored_signal: ScoredSignal, tmp_path: Path):
    store.save_result(scored_signal, scored_signal.signal.content_hash())
    jsonl_path = tmp_path / "results.jsonl"
    assert jsonl_path.exists()
    lines = jsonl_path.read_text().strip().splitlines()
    assert len(lines) == 1
    import json
    record = json.loads(lines[0])
    assert record["company"] == "Acme"
    assert record["score"] == 82
    assert record["bucket"] == "hot"


# ── Trigger cache ─────────────────────────────────────────────────────────────


def test_trigger_cache_round_trip(store: SignalStore):
    cache = {
        "abc123": {
            "required_event_types": ["job_posting"],
            "required_technologies": ["dbt"],
            "required_funding_stages": [],
            "keywords": ["data engineer"],
            "description_for_llm": "Is company hiring a dbt engineer?",
        }
    }
    store.save_trigger_cache(cache)
    loaded = store.load_trigger_cache()
    assert "abc123" in loaded
    assert loaded["abc123"]["required_technologies"] == ["dbt"]


def test_trigger_cache_empty(store: SignalStore):
    assert store.load_trigger_cache() == {}


# ── Bulk load ─────────────────────────────────────────────────────────────────


def test_load_all_results(store: SignalStore, scored_signal: ScoredSignal):
    store.save_result(scored_signal, scored_signal.signal.content_hash())
    all_results = store.load_all_results()
    assert len(all_results) == 1
    assert all_results[0].signal.id == scored_signal.signal.id
