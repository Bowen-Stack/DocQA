"""长期记忆跨租户隔离的真库回归：AsyncPostgresStore 命名空间隔离在真实 PostgreSQL 上成立。

无 ``DOCQA_TEST_PG_DSN`` 时跳过（CI 由 pgvector service 提供）。
"""

from __future__ import annotations

import os
import uuid

import pytest

from docqa_ai.governance.memory import build_memory_store, close_memory_store, setup_memory_store
from tests.conftest import make_settings

PG_DSN = os.getenv("DOCQA_TEST_PG_DSN")

pytestmark = pytest.mark.skipif(
    not PG_DSN,
    reason="set DOCQA_TEST_PG_DSN to a PostgreSQL instance to run the real-store memory isolation test",
)


@pytest.fixture
async def memory_store():
    store = build_memory_store(make_settings(pg_dsn=PG_DSN, memory_dsn=PG_DSN, memory_enabled=True))
    await setup_memory_store(store)
    try:
        yield store
    finally:
        await close_memory_store(store)


async def test_memories_are_isolated_by_tenant_and_user_on_real_postgres(memory_store) -> None:
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()

    key_a = await memory_store.remember(tenant_a, user_a, "租户 A 的偏好")
    key_b = await memory_store.remember(tenant_b, user_a, "租户 B 的偏好")
    await memory_store.remember(tenant_a, user_b, "租户 A 另一用户的偏好")

    assert await memory_store.recall(tenant_a, user_a) == ("租户 A 的偏好",)
    assert await memory_store.recall(tenant_b, user_a) == ("租户 B 的偏好",)
    assert await memory_store.recall(tenant_a, user_b) == ("租户 A 另一用户的偏好",)
    assert await memory_store.recall(tenant_b, user_b) == ()

    # 跨租户/跨用户删除不命中，只有命名空间匹配时才真正删除。
    assert await memory_store.forget(tenant_b, user_a, key_a) is False
    assert await memory_store.forget(tenant_a, user_b, key_a) is False
    assert len(await memory_store.list_facts(tenant_a, user_a)) == 1
    assert await memory_store.forget(tenant_a, user_a, key_a) is True
    assert await memory_store.list_facts(tenant_a, user_a) == ()
    assert await memory_store.forget(tenant_a, user_a, key_b) is False
    assert len(await memory_store.list_facts(tenant_b, user_a)) == 1
