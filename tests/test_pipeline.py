"""Tests for the async pipeline — all Anthropic calls are mocked."""

from __future__ import annotations

import asyncio
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from triggerscout.agent.client import AnthropicClient, CallStats, SessionStats
from triggerscout.agent.pipeline import Pipeline
from triggerscout.models import (
    ActionResult,
    ExtractedFacts,
    FundingStage,
    ScoreBucket,
    ScoreResult,
    ScoredSignal,
    Signal,
    TriggerMatch,
)
from triggerscout.store import SignalStore


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def sample_signal() -> Signal:
    return Signal(
        source="test",
        raw_text="Acme Corp is hiring a Senior Data Engineer with Snowflake and dbt. Series A company.",
    )


@pytest.fixture
def mock_facts(sample_signal: Signal) -> ExtractedFacts:
    return ExtractedFacts(
        signal_id=sample_signal.id,
        company_name="Acme Corp",
        technologies=["Snowflake", "dbt"],
        event_type="job_posting",
        funding_stage=FundingStage.SERIES_A,
        recency_days=3,
        summary="Acme Corp hiring Data Engineer with Snowflake/dbt.",
    )


@pytest.fixture
def mock_score(sample_signal: Signal) -> ScoreResult:
    return ScoreResult(
        signal_id=sample_signal.id,
        score=88,
        bucket=ScoreBucket.HOT,
        rationale="Strong ICP fit: Series A, data engineering role, core tech stack.",
    )


@pytest.fixture
def mock_action(sample_signal: Signal) -> ActionResult:
    return ActionResult(
        signal_id=sample_signal.id,
        recommended_action="Send personalized LinkedIn outreach today.",
        outreach_angle=(
            "Saw Acme is hiring for Snowflake + dbt — that's exactly DataSync's wheelhouse.\n"
            "Happy to show how we've helped similar Series A teams cut pipeline glue by 80%."
        ),
        urgency="high",
    )


@pytest.fixture
def tmp_store(tmp_path: Path) -> SignalStore:
    return SignalStore(
        db_path=tmp_path / "test.db",
        results_jsonl=tmp_path / "results.jsonl",
    )


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """Write minimal config files to a temp dir."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "product.yaml").write_text(
        "product:\n  name: DataSync Pro\n  description: A data pipeline platform.\nicp:\n  company_stage: [series_a]\n  tech_signals: [Snowflake, dbt]\n  exclusions: []\n"
    )
    (cfg / "triggers.yaml").write_text(
        "triggers:\n  - id: t1\n    description: Company hiring data engineers with dbt or Snowflake.\n    weight: 1.0\n    tags: [hiring]\n"
    )
    return cfg


# ── Helper: async generator from list ────────────────────────────────────────

async def _signals_from_list(signals: list[Signal]):
    for s in signals:
        yield s


# ── Tests ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pipeline_processes_single_signal(
    sample_signal, mock_facts, mock_score, mock_action, tmp_store, config_dir
):
    """Full pipeline run with all agent steps mocked."""
    stats = CallStats(step="test", model="mock", input_tokens=100, output_tokens=50)

    with (
        patch("triggerscout.agent.pipeline.extract_facts", new=AsyncMock(return_value=(mock_facts, stats))),
        patch("triggerscout.agent.pipeline.score_signal", new=AsyncMock(return_value=(mock_score, stats))),
        patch("triggerscout.agent.pipeline.generate_action", new=AsyncMock(return_value=(mock_action, stats))),
        patch("triggerscout.agent.pipeline.TriggerCompiler") as MockCompiler,
    ):
        # Mock compiler.match to return a single TriggerMatch
        compiler_instance = MockCompiler.return_value
        compiler_instance._cache = {}
        compiler_instance.match = AsyncMock(
            return_value=TriggerMatch(trigger_id="t1", matched=True, confidence=0.9, match_reason="Matched dbt")
        )

        pipeline = Pipeline(config_dir=str(config_dir), store=tmp_store)
        results = await pipeline.run(_signals_from_list([sample_signal]))

    assert len(results) == 1
    ss = results[0]
    assert ss.score == 88
    assert ss.bucket == ScoreBucket.HOT
    assert ss.facts.company_name == "Acme Corp"
    assert ss.action_result.urgency == "high"


@pytest.mark.asyncio
async def test_pipeline_deduplicates(
    sample_signal, mock_facts, mock_score, mock_action, tmp_store, config_dir
):
    """Second run with same signal should be a cache hit."""
    stats = CallStats(step="test", model="mock", input_tokens=50, output_tokens=25)

    with (
        patch("triggerscout.agent.pipeline.extract_facts", new=AsyncMock(return_value=(mock_facts, stats))),
        patch("triggerscout.agent.pipeline.score_signal", new=AsyncMock(return_value=(mock_score, stats))),
        patch("triggerscout.agent.pipeline.generate_action", new=AsyncMock(return_value=(mock_action, stats))),
        patch("triggerscout.agent.pipeline.TriggerCompiler") as MockCompiler,
    ):
        compiler_instance = MockCompiler.return_value
        compiler_instance._cache = {}
        compiler_instance.match = AsyncMock(
            return_value=TriggerMatch(trigger_id="t1", matched=True, confidence=0.9)
        )

        pipeline = Pipeline(config_dir=str(config_dir), store=tmp_store)
        results1 = await pipeline.run(_signals_from_list([sample_signal]))
        assert len(results1) == 1
        assert results1[0].was_cache_hit is False

        # Second run — same signal, should be cache hit
        pipeline2 = Pipeline(config_dir=str(config_dir), store=tmp_store)
        results2 = await pipeline2.run(_signals_from_list([sample_signal]))
        assert len(results2) == 1
        assert results2[0].was_cache_hit is True


@pytest.mark.asyncio
async def test_pipeline_respects_limit(
    tmp_store, config_dir
):
    """Limit parameter should cap the number of processed signals."""
    signals = [
        Signal(source="test", raw_text=f"Signal number {i} about data engineering.")
        for i in range(5)
    ]
    facts = ExtractedFacts(signal_id="x", company_name="Test Co", technologies=[], event_type="job_posting", summary="test")
    score = ScoreResult(signal_id="x", score=50, bucket=ScoreBucket.WARM, rationale="ok")
    action = ActionResult(signal_id="x", recommended_action="Act.", outreach_angle="Line 1.\nLine 2.")
    stats = CallStats(step="test", model="mock")

    with (
        patch("triggerscout.agent.pipeline.extract_facts", new=AsyncMock(return_value=(facts, stats))),
        patch("triggerscout.agent.pipeline.score_signal", new=AsyncMock(return_value=(score, stats))),
        patch("triggerscout.agent.pipeline.generate_action", new=AsyncMock(return_value=(action, stats))),
        patch("triggerscout.agent.pipeline.TriggerCompiler") as MockCompiler,
    ):
        compiler_instance = MockCompiler.return_value
        compiler_instance._cache = {}
        compiler_instance.match = AsyncMock(
            return_value=TriggerMatch(trigger_id="t1", matched=False, confidence=0.1)
        )

        pipeline = Pipeline(config_dir=str(config_dir), store=tmp_store)
        results = await pipeline.run(_signals_from_list(signals), limit=3)

    assert len(results) == 3


@pytest.mark.asyncio
async def test_pipeline_sorted_by_score_descending(
    tmp_store, config_dir
):
    """Results should be sorted hot → cold."""
    signals = [
        Signal(source="test", raw_text=f"Signal {i}") for i in range(3)
    ]
    scores_to_return = [30, 90, 60]
    call_count = [0]

    async def mock_extract(signal, client):
        facts = ExtractedFacts(signal_id=signal.id, company_name="Co", technologies=[], event_type="job_posting", summary="s")
        return facts, CallStats(step="extract", model="mock")

    async def mock_score(signal_id, facts, matches, client, product_config):
        score_val = scores_to_return[call_count[0] % 3]
        call_count[0] += 1
        sr = ScoreResult(signal_id=signal_id, score=score_val, rationale="ok")
        return sr, CallStats(step="score", model="mock")

    async def mock_action(signal_id, facts, score_result, product_name, client):
        ar = ActionResult(signal_id=signal_id, recommended_action="Act.", outreach_angle="L1\nL2")
        return ar, CallStats(step="act", model="mock")

    with (
        patch("triggerscout.agent.pipeline.extract_facts", new=mock_extract),
        patch("triggerscout.agent.pipeline.score_signal", new=mock_score),
        patch("triggerscout.agent.pipeline.generate_action", new=mock_action),
        patch("triggerscout.agent.pipeline.TriggerCompiler") as MockCompiler,
    ):
        compiler_instance = MockCompiler.return_value
        compiler_instance._cache = {}
        compiler_instance.match = AsyncMock(
            return_value=TriggerMatch(trigger_id="t1", matched=False, confidence=0.1)
        )

        pipeline = Pipeline(config_dir=str(config_dir), store=tmp_store)
        results = await pipeline.run(_signals_from_list(signals))

    scores = [r.score for r in results]
    assert scores == sorted(scores, reverse=True)
