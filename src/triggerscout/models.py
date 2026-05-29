"""Core Pydantic v2 data models for TriggerScout.

Every stage of the pipeline has a typed model so outputs are validated and
easy to serialize to JSONL / SQLite.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator


# ── Enumerations ──────────────────────────────────────────────────────────────


class SignalType(str, Enum):
    """Broad category of an incoming signal."""

    JOB_POSTING = "job_posting"
    NEWS = "news"
    SOCIAL = "social"
    FUNDING = "funding"
    OTHER = "other"


class ScoreBucket(str, Enum):
    """Human-readable buying-intent bucket derived from numeric score."""

    HOT = "hot"      # 75–100
    WARM = "warm"    # 45–74
    COLD = "cold"    # 0–44

    @classmethod
    def from_score(cls, score: int) -> "ScoreBucket":
        """Map a 0-100 score to a bucket."""
        if score >= 75:
            return cls.HOT
        if score >= 45:
            return cls.WARM
        return cls.COLD


class FundingStage(str, Enum):
    """Normalised funding round stage."""

    PRE_SEED = "pre_seed"
    SEED = "seed"
    SERIES_A = "series_a"
    SERIES_B = "series_b"
    SERIES_C_PLUS = "series_c_plus"
    UNKNOWN = "unknown"


# ── Raw Signal ────────────────────────────────────────────────────────────────


class Signal(BaseModel):
    """A raw, unprocessed signal ingested from any source."""

    id: str = Field(description="Stable content hash of the signal body.")
    source: str = Field(description="Source identifier, e.g. 'sample', 'hackernews'.")
    signal_type: SignalType = Field(default=SignalType.OTHER)
    raw_text: str = Field(description="The full raw text of the signal.")
    url: str | None = Field(default=None, description="Optional URL to the original.")
    fetched_at: datetime = Field(default_factory=datetime.utcnow)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def auto_id(cls, data: Any) -> Any:
        """Generate a stable content hash id if not provided."""
        if isinstance(data, dict) and not data.get("id"):
            raw = data.get("raw_text", "")
            data["id"] = hashlib.sha256(raw.encode()).hexdigest()[:16]
        return data

    def content_hash(self) -> str:
        """Return a stable SHA-256 hash of raw_text for dedup."""
        return hashlib.sha256(self.raw_text.encode()).hexdigest()


# ── Extracted Facts ───────────────────────────────────────────────────────────


class ExtractedFacts(BaseModel):
    """Structured facts extracted from a raw signal by the Extract agent step."""

    signal_id: str
    company_name: str | None = None
    company_domain: str | None = None
    role_title: str | None = None
    technologies: list[str] = Field(default_factory=list)
    event_type: str | None = Field(
        default=None,
        description="E.g. 'job_posting', 'funding_announcement', 'product_launch'.",
    )
    funding_stage: FundingStage | None = None
    funding_amount_usd: int | None = None
    signal_date: datetime | None = None
    recency_days: int | None = Field(
        default=None,
        description="How many days ago the signal event occurred.",
    )
    summary: str | None = Field(
        default=None, description="One-sentence summary of the signal."
    )
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


# ── Trigger ───────────────────────────────────────────────────────────────────


class Trigger(BaseModel):
    """A compiled buying-signal trigger (loaded from config/triggers.yaml)."""

    id: str
    description: str
    weight: float = Field(ge=0.0, le=1.0, default=1.0)
    tags: list[str] = Field(default_factory=list)
    compiled_matcher: dict[str, Any] | None = Field(
        default=None,
        description="LLM-compiled structured matcher — populated at runtime.",
    )

    def cache_key(self) -> str:
        """Stable key for the compiled_matcher cache."""
        return hashlib.sha256(
            json.dumps({"id": self.id, "description": self.description}).encode()
        ).hexdigest()[:16]


class TriggerMatch(BaseModel):
    """Result of matching a signal against a single trigger."""

    trigger_id: str
    matched: bool
    confidence: float = Field(ge=0.0, le=1.0, default=0.0)
    match_reason: str | None = None


# ── Score + Act ───────────────────────────────────────────────────────────────


class ScoreResult(BaseModel):
    """Buying-intent score with rationale, produced by the Score step."""

    signal_id: str
    score: int = Field(ge=0, le=100, description="0–100 buying-intent score.")
    bucket: ScoreBucket
    rationale: str = Field(description="One-paragraph explanation of the score.")
    icp_fit_notes: str | None = None
    signal_strength_notes: str | None = None
    recency_notes: str | None = None

    @model_validator(mode="before")
    @classmethod
    def derive_bucket(cls, data: Any) -> Any:
        """Auto-derive bucket from score if not supplied."""
        if isinstance(data, dict) and "score" in data and "bucket" not in data:
            data["bucket"] = ScoreBucket.from_score(int(data["score"])).value
        return data


class ActionResult(BaseModel):
    """Recommended next action and outreach angle, produced by the Act step."""

    signal_id: str
    recommended_action: str = Field(
        description="Short imperative action, e.g. 'Schedule discovery call'."
    )
    outreach_angle: str = Field(
        description="2-line personalised outreach angle for SDR / AE."
    )
    urgency: str = Field(
        default="medium",
        description="low / medium / high — drives CRM task priority.",
    )


# ── Final Output ──────────────────────────────────────────────────────────────


class ScoredSignal(BaseModel):
    """Fully processed signal — the CRM-ready output record."""

    signal: Signal
    facts: ExtractedFacts | None = None
    trigger_matches: list[TriggerMatch] = Field(default_factory=list)
    score_result: ScoreResult | None = None
    action_result: ActionResult | None = None
    # Observability
    processing_latency_ms: float | None = None
    total_tokens_used: int | None = None
    was_cache_hit: bool = False
    error: str | None = None

    @property
    def score(self) -> int | None:
        """Convenience accessor for the numeric score."""
        return self.score_result.score if self.score_result else None

    @property
    def bucket(self) -> ScoreBucket | None:
        """Convenience accessor for the score bucket."""
        return self.score_result.bucket if self.score_result else None

    def to_crm_dict(self) -> dict[str, Any]:
        """Flatten to a CRM-ready dict for JSONL export."""
        return {
            "signal_id": self.signal.id,
            "source": self.signal.source,
            "signal_type": self.signal.signal_type.value,
            "company": self.facts.company_name if self.facts else None,
            "role": self.facts.role_title if self.facts else None,
            "technologies": self.facts.technologies if self.facts else [],
            "event_type": self.facts.event_type if self.facts else None,
            "recency_days": self.facts.recency_days if self.facts else None,
            "score": self.score,
            "bucket": self.bucket.value if self.bucket else None,
            "rationale": self.score_result.rationale if self.score_result else None,
            "recommended_action": (
                self.action_result.recommended_action if self.action_result else None
            ),
            "outreach_angle": (
                self.action_result.outreach_angle if self.action_result else None
            ),
            "matched_triggers": [m.trigger_id for m in self.trigger_matches if m.matched],
            "url": self.signal.url,
            "fetched_at": self.signal.fetched_at.isoformat(),
            "latency_ms": self.processing_latency_ms,
            "tokens": self.total_tokens_used,
        }


# ── Run Summary ───────────────────────────────────────────────────────────────


class RunSummary(BaseModel):
    """Aggregate stats for a single TriggerScout run."""

    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    signals_total: int = 0
    signals_processed: int = 0
    cache_hits: int = 0
    errors: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latencies_ms: list[float] = Field(default_factory=list)

    @property
    def duration_seconds(self) -> float | None:
        """Wall-clock duration of the run in seconds."""
        if self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None

    @property
    def p50_latency_ms(self) -> float | None:
        """Median per-signal processing latency."""
        if not self.latencies_ms:
            return None
        s = sorted(self.latencies_ms)
        mid = len(s) // 2
        return s[mid]

    @property
    def p95_latency_ms(self) -> float | None:
        """95th-percentile per-signal processing latency."""
        if not self.latencies_ms:
            return None
        s = sorted(self.latencies_ms)
        idx = int(len(s) * 0.95)
        return s[min(idx, len(s) - 1)]
