"""Last answer per polled capability, kept across restarts (#1615).

Rate limits of the target APIs are tight (Solcast's hobby plan allows about ten
calls a day). Without this cache every OBS restart would spend one call per
capability. A row belongs to an instance and one capability with one set of
binding parameters; the fingerprint of the request decides whether a stored
answer still answers it, so a changed key or path is fetched anew.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CachedResponse:
    fingerprint: str
    #: The time the request was made for: its ``${date.*}`` renders from it.
    fetched_at: float
    body: bytes
    #: The last time the poll read the answer for and got a value, when it differs: a dated request sent
    #: before midnight and answered after it, or a later slot boundary (review #1629). None: ``fetched_at``.
    evaluated_at: float | None = None

    @classmethod
    def from_row(cls, row: Any) -> CachedResponse:
        evaluated_at = row["evaluated_at"]
        return cls(row["fingerprint"], float(row["fetched_at"]), bytes(row["body"]), None if evaluated_at is None else float(evaluated_at))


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
                "SELECT fingerprint, fetched_at, body, evaluated_at FROM http_api_response_cache WHERE instance_id=? AND cache_key=?",
                (self._instance_id, key),
            )
        except Exception:
            logger.exception("HTTP_API: cached response of %s could not be read", key)
            return None
        if row is None:
            return None
        cached = CachedResponse.from_row(row)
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
                    """INSERT INTO http_api_response_cache (instance_id, cache_key, fingerprint, fetched_at, body, evaluated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT (instance_id, cache_key) DO UPDATE SET
                           fingerprint = excluded.fingerprint,
                           fetched_at = excluded.fetched_at,
                           body = excluded.body,
                           evaluated_at = excluded.evaluated_at""",
                    (self._instance_id, key, cached.fingerprint, cached.fetched_at, cached.body, cached.evaluated_at),
                )
        except Exception:
            # The answer was delivered already; only the next restart pays for this.
            logger.exception("HTTP_API: response of %s could not be cached", key)

    async def mark_read(self, key: str, evaluated_at: float) -> None:
        """Note that the poll read the stored answer of *key* for *evaluated_at* and got a value.

        At a slot boundary the stored answer gives the next slot without a request. The test data
        export reads it for the last time that gave a value (review #1629).
        """
        cached = self._memory.get(key)
        if cached is None or (cached.fetched_at if cached.evaluated_at is None else cached.evaluated_at) == evaluated_at:
            return
        self._memory[key] = replace(cached, evaluated_at=evaluated_at)
        db = self._db()
        if db is None or self._instance_id is None:
            return
        try:
            async with db.transaction():
                await db.execute(
                    "UPDATE http_api_response_cache SET evaluated_at=? WHERE instance_id=? AND cache_key=? AND fingerprint=?",
                    (evaluated_at, self._instance_id, key, cached.fingerprint),
                )
        except Exception:
            logger.exception("HTTP_API: read time of %s could not be cached", key)
