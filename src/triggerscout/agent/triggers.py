"""Step 2 — Trigger compiler and matcher.

Triggers are natural-language descriptions loaded from config/triggers.yaml.
We compile each trigger once into a structured matcher dict (cached in the
store) so repeated runs don't waste tokens.

Matching uses two passes:
1. **Deterministic field checks** — fast, zero-cost checks on ExtractedFacts
   (e.g. technology list membership, funding stage enum).
2. **LLM-assisted fuzzy match** — for triggers that require judgment (e.g.
   "company is migrating away from legacy tooling"), we ask Claude once per
   trigger, per signal.  The deterministic pass gates this: we only call the
   LLM when the fast check is inconclusive.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import yaml

from triggerscout.agent.client import AnthropicClient
from triggerscout.models import ExtractedFacts, Trigger, TriggerMatch

logger = logging.getLogger(__name__)

# ── Trigger compiler ──────────────────────────────────────────────────────────

_COMPILE_SYSTEM = """You are a GTM signal analyst. Convert the following natural-language
trigger description into a structured matcher JSON object with these fields:
- required_event_types: list of event_type strings that qualify (empty = any)
- required_technologies: list of tech keywords that must appear (empty = any)
- required_funding_stages: list of funding stage strings that qualify (empty = any)
- keywords: important keywords/phrases the signal should contain for this trigger to fire
- description_for_llm: a clear one-sentence yes/no question for fuzzy matching

Respond only with valid JSON matching this schema, no prose."""

_COMPILE_TOOL: dict = {
    "name": "compile_trigger",
    "description": "Compile a NL trigger to a structured matcher.",
    "input_schema": {
        "type": "object",
        "properties": {
            "required_event_types": {"type": "array", "items": {"type": "string"}},
            "required_technologies": {"type": "array", "items": {"type": "string"}},
            "required_funding_stages": {"type": "array", "items": {"type": "string"}},
            "keywords": {"type": "array", "items": {"type": "string"}},
            "description_for_llm": {"type": "string"},
        },
        "required": [
            "required_event_types",
            "required_technologies",
            "required_funding_stages",
            "keywords",
            "description_for_llm",
        ],
    },
}

# ── Fuzzy match tool ──────────────────────────────────────────────────────────

_FUZZY_SYSTEM = """You are a GTM analyst evaluating whether a sales signal matches a trigger.
Answer with the match_signal tool — be conservative, only return matched=true when confident."""

_FUZZY_TOOL: dict = {
    "name": "match_signal",
    "description": "Determine if a signal matches a trigger.",
    "input_schema": {
        "type": "object",
        "properties": {
            "matched": {"type": "boolean"},
            "confidence": {
                "type": "number",
                "description": "0.0 to 1.0 confidence in the match decision.",
            },
            "reason": {
                "type": "string",
                "description": "One sentence explaining the match or non-match.",
            },
        },
        "required": ["matched", "confidence", "reason"],
    },
}


class TriggerCompiler:
    """Compiles NL triggers to structured matchers and caches results.

    Parameters
    ----------
    client:
        Anthropic client used for LLM compilation/matching.
    cache:
        Dict mapping ``trigger.cache_key()`` → compiled matcher dict.
        Pass in a pre-populated dict to avoid recompiling on each run.
    """

    def __init__(
        self,
        client: AnthropicClient,
        cache: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._client = client
        self._cache: dict[str, dict[str, Any]] = cache or {}

    async def compile(self, trigger: Trigger) -> dict[str, Any]:
        """Return the compiled matcher for *trigger*, compiling if not cached."""
        key = trigger.cache_key()
        if key in self._cache:
            logger.debug("Trigger compile cache hit: %s", trigger.id)
            return self._cache[key]

        logger.debug("Compiling trigger: %s", trigger.id)
        raw, _ = await self._client.tool_call(
            step="compile_trigger",
            system=_COMPILE_SYSTEM,
            user=f"Trigger: {trigger.description}",
            tools=[_COMPILE_TOOL],
            max_tokens=512,
        )
        if raw is None:
            # Fallback: empty matcher (LLM-only matching)
            raw = {
                "required_event_types": [],
                "required_technologies": [],
                "required_funding_stages": [],
                "keywords": [],
                "description_for_llm": trigger.description,
            }
        self._cache[key] = raw
        return raw

    async def match(
        self,
        trigger: Trigger,
        facts: ExtractedFacts,
        signal_text: str,
    ) -> TriggerMatch:
        """Match *facts* against *trigger*, using deterministic + fuzzy checks.

        Returns a ``TriggerMatch`` with matched flag, confidence, and reason.
        """
        matcher = await self.compile(trigger)

        # ── Pass 1: deterministic field checks ───────────────────────────────
        det_result, det_reason = _deterministic_match(matcher, facts)

        if det_result is False:
            # Hard miss — skip LLM
            return TriggerMatch(
                trigger_id=trigger.id,
                matched=False,
                confidence=0.9,
                match_reason=det_reason,
            )

        if det_result is True and (matcher.get("required_technologies") or matcher.get("required_event_types")):
            # Hard hit from field checks — still do fuzzy for confidence
            pass

        # ── Pass 2: LLM fuzzy match ───────────────────────────────────────────
        question = matcher.get("description_for_llm") or trigger.description
        user_prompt = (
            f"Trigger question: {question}\n\n"
            f"Signal facts:\n"
            f"  Company: {facts.company_name}\n"
            f"  Event type: {facts.event_type}\n"
            f"  Technologies: {', '.join(facts.technologies) or 'none mentioned'}\n"
            f"  Funding stage: {facts.funding_stage}\n"
            f"  Recency: {facts.recency_days} days ago\n"
            f"  Summary: {facts.summary}\n\n"
            f"Signal excerpt (first 600 chars):\n{signal_text[:600]}"
        )
        try:
            raw, _ = await self._client.tool_call(
                step="fuzzy_match",
                system=_FUZZY_SYSTEM,
                user=user_prompt,
                tools=[_FUZZY_TOOL],
                max_tokens=256,
            )
            if raw is None:
                raise ValueError("No tool call returned")
            return TriggerMatch(
                trigger_id=trigger.id,
                matched=bool(raw.get("matched", False)),
                confidence=float(raw.get("confidence", 0.5)),
                match_reason=raw.get("reason", ""),
            )
        except Exception as exc:
            logger.warning("Fuzzy match failed for trigger %s: %s", trigger.id, exc)
            # Fall back to deterministic result
            return TriggerMatch(
                trigger_id=trigger.id,
                matched=bool(det_result),
                confidence=0.5,
                match_reason=det_reason or "Fallback: deterministic only",
            )


def _deterministic_match(
    matcher: dict[str, Any], facts: ExtractedFacts
) -> tuple[bool | None, str]:
    """Fast field-based pre-filter.

    Returns:
        (True, reason)  — definite match
        (False, reason) — definite miss
        (None, "")      — inconclusive, proceed to LLM
    """
    # Event type filter
    req_events = matcher.get("required_event_types") or []
    if req_events and facts.event_type and facts.event_type not in req_events:
        return False, f"Event type '{facts.event_type}' not in {req_events}"

    # Funding stage filter
    req_stages = matcher.get("required_funding_stages") or []
    if req_stages:
        stage_val = facts.funding_stage.value if facts.funding_stage else None
        if stage_val not in req_stages:
            return False, f"Funding stage '{stage_val}' not in {req_stages}"

    # Technology filter — any match counts
    req_techs = [t.lower() for t in (matcher.get("required_technologies") or [])]
    if req_techs:
        signal_techs = [t.lower() for t in facts.technologies]
        matched_techs = [t for t in req_techs if any(t in st or st in t for st in signal_techs)]
        if not matched_techs:
            return False, f"Required technologies {req_techs} not found in signal"
        return True, f"Matched technologies: {matched_techs}"

    return None, ""


def load_triggers(config_path: str) -> list[Trigger]:
    """Load triggers from a YAML config file."""
    with open(config_path, "r") as f:
        data = yaml.safe_load(f)
    return [Trigger(**t) for t in data.get("triggers", [])]
