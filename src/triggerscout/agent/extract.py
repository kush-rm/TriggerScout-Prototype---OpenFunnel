"""Step 1 — Extract structured facts from a raw signal using Claude tool-use.

The extraction tool schema is defined as a JSON Schema so Claude returns a
typed payload that we validate with Pydantic.  Malformed outputs are retried
once inside ``client.tool_call``; persistent failures raise and are quarantined
by the pipeline.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from pydantic import ValidationError

from triggerscout.agent.client import AnthropicClient, CallStats
from triggerscout.models import ExtractedFacts, FundingStage, Signal

logger = logging.getLogger(__name__)

_SYSTEM = """You are a GTM intelligence analyst. Your job is to extract structured facts
from raw sales signals (job postings, news articles, social posts, funding announcements).
Be precise and conservative — only populate fields you are confident about.
Always call the extract_facts tool."""

_TOOL: dict = {
    "name": "extract_facts",
    "description": "Extract structured facts from the signal.",
    "input_schema": {
        "type": "object",
        "properties": {
            "company_name": {"type": "string", "description": "Company name, or null."},
            "company_domain": {"type": "string", "description": "Website domain, or null."},
            "role_title": {
                "type": "string",
                "description": "Job title being hired for (job postings only), or null.",
            },
            "technologies": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tech tools/platforms explicitly mentioned (Snowflake, dbt, BigQuery, etc.).",
            },
            "event_type": {
                "type": "string",
                "enum": [
                    "job_posting",
                    "funding_announcement",
                    "product_launch",
                    "acquisition",
                    "social_post",
                    "blog_post",
                    "other",
                ],
                "description": "Primary event type.",
            },
            "funding_stage": {
                "type": "string",
                "enum": ["pre_seed", "seed", "series_a", "series_b", "series_c_plus", "unknown"],
                "description": "Funding round stage if applicable, else null.",
                "nullable": True,
            },
            "funding_amount_usd": {
                "type": "integer",
                "description": "Funding amount in USD if mentioned, else null.",
                "nullable": True,
            },
            "recency_days": {
                "type": "integer",
                "description": "Approximate days ago the event occurred (0 = today). Null if unknown.",
                "nullable": True,
            },
            "summary": {
                "type": "string",
                "description": "One-sentence plain-English summary of the signal.",
            },
        },
        "required": ["company_name", "technologies", "event_type", "summary"],
    },
}


async def extract_facts(
    signal: Signal,
    client: AnthropicClient,
) -> tuple[ExtractedFacts, CallStats]:
    """Call Claude to extract structured facts from *signal*.

    Returns ``(ExtractedFacts, CallStats)``.  Raises ``ValueError`` if
    extraction fails after the built-in retry.
    """
    user_prompt = (
        f"Extract facts from this signal:\n\n"
        f"Source: {signal.source}\n"
        f"Type: {signal.signal_type.value}\n"
        f"URL: {signal.url or 'N/A'}\n\n"
        f"---\n{signal.raw_text}\n---"
    )

    raw, stats = await client.tool_call(
        step="extract",
        system=_SYSTEM,
        user=user_prompt,
        tools=[_TOOL],
        max_tokens=1024,
    )

    if raw is None:
        raise ValueError(f"Extract step returned no tool call for signal {signal.id}")

    # Coerce nulls and validate with Pydantic
    try:
        funding_stage_raw = raw.get("funding_stage")
        facts = ExtractedFacts(
            signal_id=signal.id,
            company_name=raw.get("company_name") or None,
            company_domain=raw.get("company_domain") or None,
            role_title=raw.get("role_title") or None,
            technologies=raw.get("technologies") or [],
            event_type=raw.get("event_type") or "other",
            funding_stage=(
                FundingStage(funding_stage_raw)
                if funding_stage_raw and funding_stage_raw != "null"
                else None
            ),
            funding_amount_usd=raw.get("funding_amount_usd") or None,
            recency_days=raw.get("recency_days") or None,
            summary=raw.get("summary") or "",
            raw_metadata=raw,
        )
    except (ValidationError, ValueError) as exc:
        raise ValueError(f"ExtractedFacts validation failed for {signal.id}: {exc}") from exc

    logger.debug("Extract OK: signal=%s company=%s", signal.id, facts.company_name)
    return facts, stats
