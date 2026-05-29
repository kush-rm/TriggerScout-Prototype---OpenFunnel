"""Sample signal source — reads data/sample_signals.jsonl from disk.

This is the default offline source; no network calls, no API key required.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import AsyncIterator

from triggerscout.models import Signal, SignalType


_DEFAULT_DATA_PATH = Path(__file__).parent.parent.parent.parent / "data" / "sample_signals.jsonl"


class SampleSource:
    """Loads signals from a local JSONL file.

    Parameters
    ----------
    path:
        Path to the JSONL file.  Defaults to ``data/sample_signals.jsonl``
        relative to the project root.
    """

    source_id = "sample"

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path else _DEFAULT_DATA_PATH

    async def fetch(self, limit: int | None = None) -> AsyncIterator[Signal]:
        """Yield Signal objects parsed from the JSONL file."""
        if not self._path.exists():
            raise FileNotFoundError(f"Sample data file not found: {self._path}")

        count = 0
        with self._path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                raw = json.loads(line)
                signal = Signal(
                    id=raw.get("id", ""),
                    source=self.source_id,
                    signal_type=SignalType(raw.get("signal_type", "other")),
                    raw_text=raw["raw_text"],
                    url=raw.get("url"),
                    metadata=raw.get("metadata", {}),
                )
                yield signal
                count += 1
                if limit and count >= limit:
                    break
