"""检查点生命周期钩子的分支：池 vs 非池连接、setup/close 幂等路径。"""

from __future__ import annotations

from typing import Any

import pytest

from docqa_ai.agent import checkpoint


class _FakePool:
    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    async def open(self, *, wait: bool = False) -> None:
        assert wait is True
        self.opened = True

    async def close(self) -> None:
        self.closed = True


class _FakeSaver:
    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.setup_called = False

    async def setup(self) -> None:
        self.setup_called = True


async def test_setup_and_close_checkpointer_handle_pool_and_plain_conn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(checkpoint, "AsyncConnectionPool", _FakePool)
    pool = _FakePool()
    saver = _FakeSaver(pool)
    await checkpoint.setup_checkpointer(saver)  # type: ignore[arg-type]
    assert pool.opened is True
    assert saver.setup_called is True
    await checkpoint.close_checkpointer(saver)
    assert pool.closed is True

    plain = _FakeSaver(object())
    await checkpoint.setup_checkpointer(plain)  # type: ignore[arg-type]
    assert plain.setup_called is True
    await checkpoint.close_checkpointer(plain)  # 非池连接不关闭
    await checkpoint.close_checkpointer(object())  # 无 conn 属性也不报错
