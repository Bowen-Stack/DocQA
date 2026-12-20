"""检查点按时间清理：SQL 事务、阈值计算、空集与失败脱敏。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from docqa_ai.maintenance.checkpoint_cleanup import CheckpointCleanup, purge_expired_checkpoints


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.statements: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
        self.statements.append((sql, tuple(params or ())))

    async def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    async def __aenter__(self) -> _Cursor:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _Transaction:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def __aenter__(self) -> _Transaction:
        self.log.append("begin")
        return self

    async def __aexit__(self, *args: object) -> bool:
        self.log.append("commit")
        return False


class _Connection:
    def __init__(self, cursor: _Cursor, log: list[str], fail: bool = False) -> None:
        self._cursor = cursor
        self.log = log
        self.fail = fail

    def transaction(self) -> _Transaction:
        return _Transaction(self.log)

    def cursor(self) -> _Cursor:
        return self._cursor


class _Connections:
    def __init__(self, rows: list[tuple[object, ...]], fail: bool = False) -> None:
        self.cursor = _Cursor(rows)
        self.log: list[str] = []
        self.fail = fail

    def connection(self):
        cursor = self.cursor
        log = self.log
        fail = self.fail

        class _Ctx:
            async def __aenter__(self) -> _Connection:
                if fail:
                    raise RuntimeError("pg down")
                return _Connection(cursor, log)

            async def __aexit__(self, *args: object) -> bool:
                return False

        return _Ctx()


async def test_purge_deletes_all_three_tables_in_one_transaction() -> None:
    connections = _Connections([("tenant:conv-1",), ("tenant:conv-2",)])
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    removed = await purge_expired_checkpoints(
        connections,
        older_than_hours=72,
        now=now,  # type: ignore[arg-type]
    )
    assert removed == 2
    statements = connections.cursor.statements
    assert statements[0][0].startswith("SELECT thread_id FROM checkpoints")
    assert statements[0][1] == (datetime(2026, 12, 17, 12, 0, tzinfo=UTC),)
    deletes = [sql for sql, _ in statements[1:]]
    assert deletes == [
        "DELETE FROM checkpoint_writes WHERE thread_id = ANY(%s)",
        "DELETE FROM checkpoint_blobs WHERE thread_id = ANY(%s)",
        "DELETE FROM checkpoints WHERE thread_id = ANY(%s)",
    ]
    assert all(params == (["tenant:conv-1", "tenant:conv-2"],) for _, params in statements[1:])
    assert connections.log == ["begin", "commit"]


async def test_purge_with_no_expired_threads_skips_deletes() -> None:
    connections = _Connections([])
    assert (
        await purge_expired_checkpoints(
            connections,
            older_than_hours=1,
            now=datetime(2026, 12, 20, tzinfo=UTC),  # type: ignore[arg-type]
        )
        == 0
    )
    assert len(connections.cursor.statements) == 1


async def test_purge_rejects_invalid_retention() -> None:
    with pytest.raises(ValueError):
        await purge_expired_checkpoints(_Connections([]), older_than_hours=0)  # type: ignore[arg-type]


async def test_purge_failure_is_sanitized() -> None:
    with pytest.raises(RuntimeError, match="unable to purge expired checkpoints"):
        await purge_expired_checkpoints(_Connections([], fail=True), older_than_hours=24)  # type: ignore[arg-type]


async def test_cleanup_driver_uses_configured_retention() -> None:
    connections = _Connections([("tenant:conv-1",)])
    clock = lambda: datetime(2026, 12, 20, 12, 0, tzinfo=UTC)  # noqa: E731
    cleanup = CheckpointCleanup(connections, retention_hours=24, clock=clock)  # type: ignore[arg-type]
    assert await cleanup.run_once() == 1
    assert connections.cursor.statements[0][1] == (datetime(2026, 12, 19, 12, 0, tzinfo=UTC),)


def test_checkpoint_retention_settings_have_safe_defaults() -> None:
    from tests.conftest import make_settings

    settings = make_settings()
    assert settings.checkpoint_retention_hours == 72
    assert settings.checkpoint_cleanup_interval_seconds == 3600
    assert settings.checkpoint_retention_hours >= 1
