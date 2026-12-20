"""按时间清理遗留在 LangGraph checkpoint 表里的对话检查点。

正常完成的问答会在终态删除 thread；待审批（interrupt）或失败/崩溃遗留的 thread 不会
自然消失。这里按每个 thread 最新 checkpoint 的时间戳判断是否超过保留时长，并在单个事务里
清理 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 三张表。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from docqa_ai.rag.pg_connection import PgConnectionProvider

LOGGER = logging.getLogger(__name__)

_TS_EXPR = (
    "CASE WHEN checkpoint->>'ts' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T' "
    "THEN (checkpoint->>'ts')::timestamptz ELSE to_timestamp(0) END"
)


async def purge_expired_checkpoints(
    connections: PgConnectionProvider,
    *,
    older_than_hours: int,
    now: datetime | None = None,
) -> int:
    """Delete threads whose newest checkpoint is older than ``older_than_hours``.

    Returns the number of removed threads. The SELECT and all DELETEs run on one connection
    inside one transaction, so dependent rows never outlive (or precede) their thread row.
    """

    if older_than_hours < 1:
        raise ValueError("older_than_hours must be at least 1")
    cutoff = (now or datetime.now(UTC)) - timedelta(hours=older_than_hours)
    select_sql = f"SELECT thread_id FROM checkpoints GROUP BY thread_id HAVING MAX({_TS_EXPR}) < %s"
    try:
        async with connections.connection() as connection:
            async with connection.transaction():
                async with connection.cursor() as cursor:
                    await cursor.execute(select_sql, (cutoff,))
                    rows = await cursor.fetchall()
                    thread_ids = [str(row[0]) for row in rows if row and row[0] is not None]
                    if not thread_ids:
                        return 0
                    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                        await cursor.execute(
                            f"DELETE FROM {table} WHERE thread_id = ANY(%s)",
                            (thread_ids,),
                        )
    except Exception as exc:  # noqa: BLE001 - driver details are sanitized
        raise RuntimeError("unable to purge expired checkpoints") from exc
    return len(thread_ids)


class CheckpointCleanup:
    """Periodic cleanup driver used by the API lifespan and tests."""

    def __init__(
        self,
        connections: PgConnectionProvider,
        *,
        retention_hours: int,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._connections = connections
        self._retention_hours = retention_hours
        self._clock = clock or (lambda: datetime.now(UTC))

    async def run_once(self) -> int:
        return await purge_expired_checkpoints(
            self._connections,
            older_than_hours=self._retention_hours,
            now=self._clock(),
        )

    async def run_forever(self, interval_seconds: int) -> None:
        while True:
            try:
                removed = await self.run_once()
                if removed:
                    LOGGER.info("Purged %d expired checkpoint thread(s)", removed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - cleanup must not kill the app
                LOGGER.warning("Checkpoint cleanup failed: %s", type(exc).__name__)
            await asyncio.sleep(max(1, interval_seconds))
