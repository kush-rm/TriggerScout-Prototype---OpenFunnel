"""HackerNews 'Who is Hiring' live signal source.

Uses the public HN Firebase REST API — no auth required.
Enable by setting ``TRIGGERSCOUT_LIVE_HN=true`` in .env or passing
``--source hn`` to the CLI.

The canonical "Who is Hiring" thread appears on the first Monday of each
month under the HN user `whoishiring`.  We fetch the latest such thread,
then retrieve each top-level comment (one job posting = one signal).
"""

from __future__ import annotations

import asyncio
import os
from typing import AsyncIterator

import httpx

from triggerscout.models import Signal, SignalType


_HN_BASE = "https://hacker-news.firebaseio.com/v0"
_WHOISHIRING_USER = "whoishiring"
_CONCURRENCY = 20  # parallel comment fetches


class HackerNewsSource:
    """Live fetcher for the monthly HN 'Who is Hiring' thread.

    Parameters
    ----------
    client:
        Optional pre-built ``httpx.AsyncClient``.  Useful for testing.
    """

    source_id = "hackernews"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def _get_json(self, client: httpx.AsyncClient, url: str) -> dict | list | None:
        """GET *url* and return parsed JSON, or None on error."""
        try:
            resp = await client.get(url, timeout=10.0)
            resp.raise_for_status()
            return resp.json()
        except Exception:
            return None

    async def _find_latest_hiring_thread(self, client: httpx.AsyncClient) -> int | None:
        """Return the item-id of the most recent 'Who is Hiring' thread."""
        user_url = f"{_HN_BASE}/user/{_WHOISHIRING_USER}.json"
        user = await self._get_json(client, user_url)
        if not user or "submitted" not in user:
            return None
        # Submissions are newest-first; find the first "Ask HN: Who is hiring"
        for item_id in user["submitted"]:
            item_url = f"{_HN_BASE}/item/{item_id}.json"
            item = await self._get_json(client, item_url)
            if item and "who is hiring" in (item.get("title") or "").lower():
                return item_id
        return None

    async def _fetch_comment(
        self, client: httpx.AsyncClient, item_id: int, sem: asyncio.Semaphore
    ) -> Signal | None:
        """Fetch a single HN comment and wrap it as a Signal."""
        async with sem:
            url = f"{_HN_BASE}/item/{item_id}.json"
            item = await self._get_json(client, url)
            if not item or item.get("deleted") or item.get("dead"):
                return None
            text = item.get("text", "") or ""
            if not text.strip():
                return None
            return Signal(
                source=self.source_id,
                signal_type=SignalType.JOB_POSTING,
                raw_text=text,
                url=f"https://news.ycombinator.com/item?id={item_id}",
                metadata={"hn_id": item_id, "by": item.get("by", "")},
            )

    async def fetch(self, limit: int | None = None) -> AsyncIterator[Signal]:
        """Yield job-posting Signals from the latest HN hiring thread."""
        async with (
            self._external_client
            if self._external_client
            else httpx.AsyncClient()
        ) as client:
            thread_id = await self._find_latest_hiring_thread(client)
            if not thread_id:
                return

            thread_url = f"{_HN_BASE}/item/{thread_id}.json"
            thread = await self._get_json(client, thread_url)
            if not thread:
                return

            kids = thread.get("kids", [])
            if limit:
                kids = kids[:limit]

            sem = asyncio.Semaphore(_CONCURRENCY)
            tasks = [self._fetch_comment(client, kid, sem) for kid in kids]
            for coro in asyncio.as_completed(tasks):
                signal = await coro
                if signal:
                    yield signal
