"""Step 3 — Score: produce a 0-100 buying-intent score with rationale.

Uses Claude tool-use so the output is typed JSON that we validate with
Pydantic.  The score weighs three factors:
  - ICP fit (does the company match the ideal customer profile?)
  - Signal strength (how strong/direct is the buying signal?)
  - Recency (how fresh is the signal?)

The product ICP description is injected from config/product.yaml.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from triggerscout.agent.client import AnthropicClient, CallStats
from triggerscout.models import ExtractedFacts, ScoreBucket, ScoreResult, TriggerMatch

logger = logging.getLogger(__name__)

_TOOL: dict = {
    "name": "score_signal",
    "description": "Score a sales signal for buying intent.",
    "input_schema": {
        "type": "object",
        "properties": {
            "score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Overall buying-intent score 0-100.",
            },
            "rationale": {
                "type": "string",
                "description": "One paragraph explaining the score, covering ICP fit, signal strength, and recency.",
            },
            "icp_fit_notes": {
                "type": "string",
                "description": "How well does the company match the ICP?",
            },
            "signal_strength_notes": {
                "type": "string",
                "description": "How strong/direct is the buying signal?",
            },
            "recency_notes": {
                "type": "string",
                "description": "How fresh is the signal? Any time-pressure?",
            },
        },
        "required": ["score", "rationale"],
    },
}


def _build_system(product_config: dict[str, Any]) -> str:
    product = product_config.get("product", {})
    icp = product_config.get("icp", {})
    return f"""You are a senior GTM analyst scoring sales signals for buying intent.

Product: {product.get('name', 'DataSync Pro')}
Description: {product.get('description', '')}

Ideal Customer Profile:
- Company stage: {icp.get('company_stage', [])}
- Headcount: {icp.get('headcount_range', {})}
- Target roles: {icp.get('target_roles', [])}
- Tech signals: {icp.get('tech_signals', [])}
- Verticals: {icp.get('verticals', [])}
- Exclusions (NOT a fit): {icp.get('exclusions', [])}

Score 0-100 where:
  75-100 = Hot (strong ICP fit + direct buying signal + recent)
  45-74  = Warm (partial fit or indirect signal)
  0-44   = Cold (poor fit, noise, or exclusion list)

Be calibrated and conservative. Consulting/staffing firms score ≤20.
Always call the score_signal tool."""


async def score_signal(
    signal_id: str,
    facts: ExtractedFacts,
    matches: list[TriggerMatch],
    client: AnthropicClient,
    product_config: dict[str, Any],
) -> tuple[ScoreResult, CallStats]:
    """Score a signal for buying intent.

    Parameters
    ----------
    signal_id:
        ID of the original signal.
    facts:
        Extracted facts from step 1.
    matches:
        Trigger match results from step 2.
    client:
        Anthropic client.
    product_config:
        Parsed product.yaml dict.

    Returns
    -------
    (ScoreResult, CallStats)
    """
    matched_triggers = [m for m in matches if m.matched]
    trigger_summary = (
        "\n".join(
            f"  - {m.trigger_id} (confidence={m.confidence:.2f}): {m.match_reason}"
            for m in matched_triggers
        )
        or "  None matched."
    )

    user_prompt = (
        f"Score this sales signal:\n\n"
        f"Company: {facts.company_name or 'Unknown'}\n"
        f"Event type: {facts.event_type}\n"
        f"Role: {facts.role_title or 'N/A'}\n"
        f"Technologies: {', '.join(facts.technologies) or 'none'}\n"
        f"Funding stage: {facts.funding_stage.value if facts.funding_stage else 'unknown'}\n"
        f"Funding amount: ${facts.funding_amount_usd:,}" if facts.funding_amount_usd else f"Funding amount: N/A"
        f"\nRecency: {facts.recency_days} days ago\n"
        f"Summary: {facts.summary}\n\n"
        f"Matched triggers:\n{trigger_summary}"
    )

    raw, stats = await client.tool_call(
        step="score",
        system=_build_system(product_config),
        user=user_prompt,
        tools=[_TOOL],
        max_tokens=768,
    )

    if raw is None:
        raise ValueError(f"Score step returned no tool call for signal {signal_id}")

    try:
        result = ScoreResult(
            signal_id=signal_id,
            score=int(raw["score"]),
            rationale=raw.get("rationale", ""),
            icp_fit_notes=raw.get("icp_fit_notes"),
            signal_strength_notes=raw.get("signal_strength_notes"),
            recency_notes=raw.get("recency_notes"),
        )
    except (ValidationError, KeyError, ValueError) as exc:
        raise ValueError(f"ScoreResult validation failed for {signal_id}: {exc}") from exc

    logger.debug(
        "Score OK: signal=%s score=%d bucket=%s",
        signal_id,
        result.score,
        result.bucket.value,
    )
    return result, stats
