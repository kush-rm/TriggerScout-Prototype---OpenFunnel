"""Step 4 — Act: generate recommended next action and outreach angle.

This step is intentionally lightweight — it takes the scored signal and
produces two things:
1. A short recommended action (e.g. "Schedule discovery call today").
2. A 2-line personalised outreach angle tailored to the specific signal.

We use tool-use so the output is typed and parseable.
"""

from __future__ import annotations

import logging

from pydantic import ValidationError

from triggerscout.agent.client import AnthropicClient, CallStats
from triggerscout.models import ActionResult, ExtractedFacts, ScoreResult

logger = logging.getLogger(__name__)

_SYSTEM = """You are a sales development representative (SDR) writing personalised outreach.
Given a scored sales signal, recommend a next action and write a 2-line outreach angle.

The outreach angle must:
1. Reference the specific trigger (e.g. the job posting, funding round, or social post).
2. Connect it naturally to how the product solves the implied pain or opportunity.
3. Sound human and specific — not generic marketing copy.
4. Be exactly 2 lines (each line ≤ 100 chars).

Always call the generate_action tool."""

_TOOL: dict = {
    "name": "generate_action",
    "description": "Generate a recommended action and outreach angle for a sales signal.",
    "input_schema": {
        "type": "object",
        "properties": {
            "recommended_action": {
                "type": "string",
                "description": "Short imperative action, ≤15 words. E.g. 'Send LinkedIn connection request with note today.'",
            },
            "outreach_angle": {
                "type": "string",
                "description": "Exactly 2 lines separated by a newline. Each line ≤100 chars.",
            },
            "urgency": {
                "type": "string",
                "enum": ["low", "medium", "high"],
                "description": "Priority level — high if signal is very fresh or hot.",
            },
        },
        "required": ["recommended_action", "outreach_angle", "urgency"],
    },
}


async def generate_action(
    signal_id: str,
    facts: ExtractedFacts,
    score_result: ScoreResult,
    product_name: str,
    client: AnthropicClient,
) -> tuple[ActionResult, CallStats]:
    """Generate next action and outreach angle for a scored signal.

    Parameters
    ----------
    signal_id:
        Original signal ID.
    facts:
        Extracted facts from step 1.
    score_result:
        Score from step 3.
    product_name:
        Product name from config (for personalisation).
    client:
        Anthropic client.

    Returns
    -------
    (ActionResult, CallStats)
    """
    user_prompt = (
        f"Product: {product_name}\n\n"
        f"Signal:\n"
        f"  Company: {facts.company_name or 'Unknown'}\n"
        f"  Event: {facts.event_type} — {facts.summary}\n"
        f"  Role: {facts.role_title or 'N/A'}\n"
        f"  Technologies: {', '.join(facts.technologies) or 'none'}\n"
        f"  Funding: {facts.funding_stage.value if facts.funding_stage else 'n/a'}"
        + (f" (${facts.funding_amount_usd:,})" if facts.funding_amount_usd else "")
        + f"\n"
        f"  Recency: {facts.recency_days or '?'} days ago\n\n"
        f"Score: {score_result.score}/100 ({score_result.bucket.value})\n"
        f"Rationale: {score_result.rationale}\n\n"
        f"Write a specific, personalised outreach angle and recommended action."
    )

    raw, stats = await client.tool_call(
        step="act",
        system=_SYSTEM,
        user=user_prompt,
        tools=[_TOOL],
        max_tokens=512,
    )

    if raw is None:
        raise ValueError(f"Act step returned no tool call for signal {signal_id}")

    try:
        result = ActionResult(
            signal_id=signal_id,
            recommended_action=raw["recommended_action"],
            outreach_angle=raw["outreach_angle"],
            urgency=raw.get("urgency", "medium"),
        )
    except (ValidationError, KeyError) as exc:
        raise ValueError(f"ActionResult validation failed for {signal_id}: {exc}") from exc

    logger.debug("Act OK: signal=%s action=%s", signal_id, result.recommended_action)
    return result, stats
