"""Tests for trigger compiler and matcher — no live API calls."""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock

from triggerscout.agent.client import AnthropicClient, CallStats
from triggerscout.agent.triggers import TriggerCompiler, _deterministic_match, load_triggers
from triggerscout.models import ExtractedFacts, FundingStage, Trigger, TriggerMatch


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_client(tool_response: dict | None = None) -> AnthropicClient:
    """Return a mock AnthropicClient whose tool_call returns tool_response."""
    client = MagicMock(spec=AnthropicClient)
    stats = CallStats(step="test", model="claude-test")
    client.tool_call = AsyncMock(return_value=(tool_response, stats))
    return client


def _make_facts(**kwargs) -> ExtractedFacts:
    defaults = dict(
        signal_id="sig1",
        company_name="Acme",
        technologies=[],
        event_type="job_posting",
        funding_stage=None,
        recency_days=5,
        summary="A test signal.",
    )
    defaults.update(kwargs)
    return ExtractedFacts(**defaults)


# ── _deterministic_match ──────────────────────────────────────────────────────


def test_deterministic_match_event_type_miss():
    matcher = {"required_event_types": ["funding_announcement"], "required_technologies": [], "required_funding_stages": []}
    facts = _make_facts(event_type="job_posting")
    result, reason = _deterministic_match(matcher, facts)
    assert result is False
    assert "job_posting" in reason


def test_deterministic_match_tech_hit():
    matcher = {
        "required_event_types": [],
        "required_technologies": ["Snowflake", "dbt"],
        "required_funding_stages": [],
    }
    facts = _make_facts(technologies=["dbt", "Airflow"])
    result, reason = _deterministic_match(matcher, facts)
    assert result is True
    assert "dbt" in reason.lower()


def test_deterministic_match_tech_miss():
    matcher = {
        "required_event_types": [],
        "required_technologies": ["Snowflake"],
        "required_funding_stages": [],
    }
    facts = _make_facts(technologies=["BigQuery"])
    result, reason = _deterministic_match(matcher, facts)
    assert result is False


def test_deterministic_match_funding_stage_miss():
    matcher = {
        "required_event_types": [],
        "required_technologies": [],
        "required_funding_stages": ["series_a", "series_b"],
    }
    facts = _make_facts(funding_stage=FundingStage.SEED)
    result, reason = _deterministic_match(matcher, facts)
    assert result is False


def test_deterministic_match_inconclusive():
    matcher = {"required_event_types": [], "required_technologies": [], "required_funding_stages": []}
    facts = _make_facts()
    result, reason = _deterministic_match(matcher, facts)
    assert result is None


# ── TriggerCompiler ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_compiler_uses_cache():
    compiled = {
        "required_event_types": [],
        "required_technologies": ["dbt"],
        "required_funding_stages": [],
        "keywords": ["data engineer"],
        "description_for_llm": "Is the company hiring a data engineer with dbt?",
    }
    trigger = Trigger(id="t1", description="Company is hiring a data engineer with dbt.")
    client = _make_client(compiled)

    compiler = TriggerCompiler(client)
    result1 = await compiler.compile(trigger)
    result2 = await compiler.compile(trigger)  # should use cache

    assert result1 == result2
    assert client.tool_call.call_count == 1  # only compiled once


@pytest.mark.asyncio
async def test_compiler_prepopulated_cache():
    trigger = Trigger(id="t1", description="Hiring data engineers.")
    cached = {"required_event_types": ["job_posting"], "required_technologies": [], "required_funding_stages": [], "keywords": [], "description_for_llm": "test"}
    client = _make_client()
    compiler = TriggerCompiler(client, cache={trigger.cache_key(): cached})
    result = await compiler.compile(trigger)
    assert result == cached
    client.tool_call.assert_not_called()


@pytest.mark.asyncio
async def test_match_deterministic_miss_skips_llm():
    """If deterministic check returns False, LLM should not be called."""
    compiled = {
        "required_event_types": ["funding_announcement"],
        "required_technologies": [],
        "required_funding_stages": [],
        "keywords": [],
        "description_for_llm": "Did the company raise funding?",
    }
    trigger = Trigger(id="t1", description="Company raised funding.")
    client = _make_client(compiled)
    compiler = TriggerCompiler(client, cache={trigger.cache_key(): compiled})

    facts = _make_facts(event_type="job_posting")
    match = await compiler.match(trigger, facts, "raw text")

    assert match.matched is False
    # tool_call called 0 times (cache hit + deterministic miss skips LLM)
    client.tool_call.assert_not_called()


@pytest.mark.asyncio
async def test_match_llm_called_when_inconclusive():
    compiled = {
        "required_event_types": [],
        "required_technologies": [],
        "required_funding_stages": [],
        "keywords": [],
        "description_for_llm": "Is the company migrating data infrastructure?",
    }
    fuzzy_response = {"matched": True, "confidence": 0.85, "reason": "Signal mentions migration."}
    trigger = Trigger(id="t1", description="Company migrating data infra.")
    client = _make_client(fuzzy_response)
    compiler = TriggerCompiler(client, cache={trigger.cache_key(): compiled})

    facts = _make_facts(event_type="blog_post")
    match = await compiler.match(trigger, facts, "We are migrating off Hadoop to Snowflake.")

    assert match.matched is True
    assert match.confidence == pytest.approx(0.85)
    client.tool_call.assert_called_once()


# ── load_triggers ─────────────────────────────────────────────────────────────


def test_load_triggers(tmp_path):
    yaml_content = """
triggers:
  - id: hiring_de
    description: Company is hiring a data engineer.
    weight: 1.0
    tags: [hiring]
  - id: recent_funding
    description: Company raised Series A.
    weight: 0.9
    tags: [funding]
"""
    config = tmp_path / "triggers.yaml"
    config.write_text(yaml_content)

    triggers = load_triggers(str(config))
    assert len(triggers) == 2
    assert triggers[0].id == "hiring_de"
    assert triggers[1].weight == pytest.approx(0.9)
