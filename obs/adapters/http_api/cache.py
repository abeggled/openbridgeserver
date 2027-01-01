"""Last answer per polled capability, kept across restarts (#1615).

Rate limits of the target APIs are tight (Solcast's hobby plan allows about ten
calls a day). Without this cache every OBS restart would spend one call per
capability. A row belongs to an instance and one capability with one set of
binding parameters; the fingerprint of the request decides whether a stored
answer still answers it, so a changed key or path is fetched anew.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CachedResponse:
    fingerprint: str
    fetched_at: float
    body: bytes


class ResponseCache:
    """Reads and writes ``http_api_response_cache``; without a database it only keeps memory."""

    def __init__(self, instance_id: str | None) -> None:
        self._instance_id = instance_id
        self._memory: dict[str, CachedResponse] = {}

    @staticmethod
    def _db() -> Any:
        """The Database singleton, imported lazily like other adapters do; None before init_db()."""
        from obs.db.database import get_db

        try:
            return get_db()
        except RuntimeError:
            return None

    async def load(self, key: str) -> CachedResponse | None:
        if key in self._memory:
            return self._memory[key]
        db = self._db()
        if db is None or self._instance_id is None:
            return None
        try:
            row = await db.fetchone(
                "SELECT fingerprint, fetched_at, body FROM http_api_response_cache WHERE instance_id=? AND cache_key=?",
                (self._instance_id, key),
            )
        except Exception:
            logger.exception("HTTP_API: cached response of %s could not be read", key)
            return None
        if row is None:
            return None
        cached = CachedResponse(row["fingerprint"], float(row["fetched_at"]), bytes(row["body"]))
        self._memory[key] = cached
        return cached

    async def store(self, key: str, cached: CachedResponse) -> None:
        self._memory[key] = cached
        db = self._db()
        if db is None or self._instance_id is None:
            return
        try:
            async with db.transaction():
                await db.execute(
                    """INSERT INTO http_api_response_cache (instance_id, cache_key, fingerprint, fetched_at, body)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (instance_id, cache_key) DO UPDATE SET
                           fingerprint = excluded.fingerprint,
                           fetched_at = excluded.fetched_at,
                           body = excluded.body""",
                    (self._instance_id, key, cached.fingerprint, cached.fetched_at, cached.body),
                )
        except Exception:
            # The answer was delivered already; only the next restart pays for this.
            logger.exception("HTTP_API: response of %s could not be cached", key)
