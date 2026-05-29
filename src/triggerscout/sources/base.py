"""Base protocol for all signal sources.

Each source is an async generator of Signal objects.  Sources must be
stateless — all state lives in the pipeline / store layer.
"""

from __future__ import annotations

from typing import AsyncIterator, Protocol, runtime_checkable

from triggerscout.models import Signal


@runtime_checkable
class SignalSource(Protocol):
    """Protocol that every signal source must satisfy."""

    source_id: str

    async def fetch(self, limit: int | None = None) -> AsyncIterator[Signal]:
        """Yield Signal objects, up to *limit* (None = all available).

        Implementations should be lazy where possible so we don't buffer
        large datasets in memory.
        """
        ...  # pragma: no cover
