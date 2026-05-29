"""Thin async Anthropic wrapper with token + latency tracking.

All agent steps import this module rather than instantiating the SDK client
directly so observability is centralised and easy to swap out.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

import anthropic


# ── Usage tracking ────────────────────────────────────────────────────────────


@dataclass
class CallStats:
    """Per-call observability record."""

    step: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def estimated_cost_usd(self) -> float:
        """Rough cost estimate based on claude-sonnet-4-6 pricing."""
        # $3/M input, $15/M output (approximate)
        return (self.input_tokens * 3 + self.output_tokens * 15) / 1_000_000


@dataclass
class SessionStats:
    """Accumulated stats for a session / pipeline run."""

    calls: list[CallStats] = field(default_factory=list)

    def record(self, stats: CallStats) -> None:
        self.calls.append(stats)

    @property
    def total_tokens(self) -> int:
        return sum(c.total_tokens for c in self.calls)

    @property
    def total_cost_usd(self) -> float:
        return sum(c.estimated_cost_usd for c in self.calls)

    @property
    def total_latency_ms(self) -> float:
        return sum(c.latency_ms for c in self.calls)


# ── Client wrapper ────────────────────────────────────────────────────────────


class AnthropicClient:
    """Async Anthropic client with per-call token and latency tracking.

    Parameters
    ----------
    api_key:
        Anthropic API key.  Defaults to ``ANTHROPIC_API_KEY`` env var.
    model:
        Model ID.  Defaults to ``ANTHROPIC_MODEL`` env var or
        ``claude-sonnet-4-6``.
    session_stats:
        Shared ``SessionStats`` object; call stats are appended here.
    """

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        session_stats: SessionStats | None = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
        self._client = anthropic.AsyncAnthropic(api_key=self._api_key)
        self.stats = session_stats or SessionStats()

    async def tool_call(
        self,
        *,
        step: str,
        system: str,
        user: str,
        tools: list[dict],
        max_tokens: int = 1024,
    ) -> tuple[dict | None, CallStats]:
        """Make a tool-use call and return (first tool input dict, stats).

        Retries once on a malformed / missing tool call before returning None.
        """
        t0 = time.monotonic()
        for attempt in range(2):
            try:
                resp = await self._client.messages.create(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    tools=tools,
                    tool_choice={"type": "any"},
                )
                latency_ms = (time.monotonic() - t0) * 1000
                usage = resp.usage
                stats = CallStats(
                    step=step,
                    model=self.model,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    latency_ms=latency_ms,
                )
                self.stats.record(stats)
                # Extract first tool_use block
                for block in resp.content:
                    if block.type == "tool_use":
                        return block.input, stats
                # No tool block — retry once
                if attempt == 0:
                    continue
                return None, stats
            except Exception as exc:
                if attempt == 1:
                    latency_ms = (time.monotonic() - t0) * 1000
                    stats = CallStats(step=step, model=self.model, latency_ms=latency_ms)
                    self.stats.record(stats)
                    raise exc
        return None, CallStats(step=step, model=self.model)

    async def text_call(
        self,
        *,
        step: str,
        system: str,
        user: str,
        max_tokens: int = 512,
    ) -> tuple[str, CallStats]:
        """Make a plain text (non-tool) call and return (text, stats)."""
        t0 = time.monotonic()
        resp = await self._client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        latency_ms = (time.monotonic() - t0) * 1000
        usage = resp.usage
        stats = CallStats(
            step=step,
            model=self.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=latency_ms,
        )
        self.stats.record(stats)
        text = "".join(
            block.text for block in resp.content if hasattr(block, "text")
        )
        return text, stats
