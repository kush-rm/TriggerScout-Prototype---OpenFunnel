"""Tests for triggerscout.models — no live API calls."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from triggerscout.models import (
    ActionResult,
    ExtractedFacts,
    FundingStage,
    RunSummary,
    ScoreBucket,
    ScoreResult,
    ScoredSignal,
    Signal,
    SignalType,
    Trigger,
    TriggerMatch,
)
from datetime import datetime


# ── Signal ────────────────────────────────────────────────────────────────────


def test_signal_auto_id():
    s = Signal(source="test", raw_text="hello world")
    assert len(s.id) == 16  # 16-char hex
    assert s.id == Signal(source="test", raw_text="hello world").id  # stable


def test_signal_explicit_id():
    s = Signal(id="abc123", source="test", raw_text="text")
    assert s.id == "abc123"


def test_signal_content_hash_is_stable():
    s = Signal(source="test", raw_text="some text")
    assert s.content_hash() == s.content_hash()


def test_signal_defaults():
    s = Signal(source="sample", raw_text="x")
    assert s.signal_type == SignalType.OTHER
    assert s.url is None
    assert isinstance(s.fetched_at, datetime)


# ── ScoreBucket ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "score,expected",
    [
        (0, ScoreBucket.COLD),
        (44, ScoreBucket.COLD),
        (45, ScoreBucket.WARM),
        (74, ScoreBucket.WARM),
        (75, ScoreBucket.HOT),
        (100, ScoreBucket.HOT),
    ],
)
def test_score_bucket_from_score(score, expected):
    assert ScoreBucket.from_score(score) == expected


# ── ScoreResult ───────────────────────────────────────────────────────────────


def test_score_result_auto_bucket():
    sr = ScoreResult(signal_id="sig1", score=80, rationale="great fit")
    assert sr.bucket == ScoreBucket.HOT


def test_score_result_explicit_bucket():
    sr = ScoreResult(
        signal_id="sig1", score=50, bucket=ScoreBucket.WARM, rationale="ok"
    )
    assert sr.bucket == ScoreBucket.WARM


def test_score_result_out_of_range():
    with pytest.raises(ValidationError):
        ScoreResult(signal_id="s", score=101, bucket=ScoreBucket.HOT, rationale="x")


# ── Trigger ───────────────────────────────────────────────────────────────────


def test_trigger_cache_key_stable():
    t = Trigger(id="t1", description="Company is hiring data engineers.")
    assert t.cache_key() == t.cache_key()


def test_trigger_weight_validation():
    with pytest.raises(ValidationError):
        Trigger(id="t1", description="x", weight=1.5)


# ── ScoredSignal ──────────────────────────────────────────────────────────────


def test_scored_signal_crm_dict():
    sig = Signal(source="sample", raw_text="Acme is hiring a data engineer with dbt.")
    facts = ExtractedFacts(
        signal_id=sig.id,
        company_name="Acme Corp",
        role_title="Data Engineer",
        technologies=["dbt", "Snowflake"],
        event_type="job_posting",
        recency_days=5,
    )
    score = ScoreResult(signal_id=sig.id, score=85, rationale="Strong ICP fit.")
    action = ActionResult(
        signal_id=sig.id,
        recommended_action="Reach out on LinkedIn",
        outreach_angle="Saw your dbt job posting — DataSync removes the glue code.",
    )
    matches = [TriggerMatch(trigger_id="t1", matched=True, confidence=0.9)]
    ss = ScoredSignal(
        signal=sig,
        facts=facts,
        score_result=score,
        action_result=action,
        trigger_matches=matches,
    )
    crm = ss.to_crm_dict()
    assert crm["company"] == "Acme Corp"
    assert crm["score"] == 85
    assert crm["bucket"] == "hot"
    assert "t1" in crm["matched_triggers"]


def test_scored_signal_score_property():
    sig = Signal(source="test", raw_text="test")
    ss = ScoredSignal(signal=sig)
    assert ss.score is None
    assert ss.bucket is None


# ── RunSummary ────────────────────────────────────────────────────────────────


def test_run_summary_latencies():
    rs = RunSummary(
        run_id="r1",
        started_at=datetime(2024, 1, 1, 0, 0, 0),
        finished_at=datetime(2024, 1, 1, 0, 0, 10),
        latencies_ms=[100.0, 200.0, 300.0, 400.0, 500.0],
    )
    assert rs.p50_latency_ms == 300.0
    assert rs.p95_latency_ms == 500.0
    assert rs.duration_seconds == 10.0


def test_run_summary_empty_latencies():
    rs = RunSummary(run_id="r1", started_at=datetime.utcnow())
    assert rs.p50_latency_ms is None
    assert rs.p95_latency_ms is None
