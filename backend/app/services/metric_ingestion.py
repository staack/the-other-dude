"""Common helpers for TimescaleDB metric subscribers."""

from collections.abc import Iterable
from datetime import datetime, timezone
from itertools import batched

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Bound the additional memory required to bind large interface or client lists.
BATCH_SIZE = 500


def parse_timestamp(val: str | None) -> datetime:
    """Parse an ISO 8601 / RFC 3339 timestamp string into a datetime object."""
    if not val:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.now(timezone.utc)


async def insert_metric_rows(session: AsyncSession, sql: str, rows: Iterable[dict]) -> None:
    """Batch rows from one event. Its caller owns the transaction and NATS acknowledgment."""
    statement = text(sql)
    for batch in batched(rows, BATCH_SIZE):
        # Keep single-row events on the direct path. A list invokes executemany.
        await session.execute(statement, batch[0] if len(batch) == 1 else list(batch))
