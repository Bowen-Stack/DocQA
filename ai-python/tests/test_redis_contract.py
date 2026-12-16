"""真实 Redis 契约：预算原子操作、限流窗口与 fail-closed。

为什么必须是真库：预算的 `_transact_increment` / `settle_tokens` 用 WATCH/MULTI
做「读-判-写」，限流用 INCR+EXPIRE 做固定窗口。fakeredis 的 pipeline 在并发下
退化为单线程顺序执行，「多个 worker 同时消费不会超发」这条恰恰验证不到。
本文件的原子性用例开真并发连接，是替身无法给出的证据。

开关：未设置 ``DOCQA_TEST_REDIS_URL`` 时整文件跳过（与 test_pg_contract.py 同约定）。
CI 需提供 redis service 并注入该变量，否则「预算超发」这条门禁不会真正运行。
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from docqa_ai.governance.budget import (
    BudgetStateInvalid,
    BudgetUnavailable,
    RedisBudgetStore,
)
from docqa_ai.governance.tool_rate_limit import (
    RedisToolRateLimiter,
    ToolRateLimitUnavailable,
)

REDIS_URL = os.getenv("DOCQA_TEST_REDIS_URL")

pytestmark = pytest.mark.skipif(
    not REDIS_URL,
    reason="set DOCQA_TEST_REDIS_URL to a Redis instance to run the real-Redis contract",
)

# 与 agent-gateway RedisBudgetStore.initialize 写出的 hash 逐字段一致（camelCase）。
JAVA_SEEDED_HASH = {
    "tokensUsed": "120",
    "toolCallsMade": "1",
    "roundsUsed": "2",
    "tokenBudget": "8000",
    "maxToolCalls": "3",
    "maxRounds": "8",
    "deadlineAt": "2026-12-14T10:00:00Z",
}


@pytest.fixture
async def redis():
    client = Redis.from_url(REDIS_URL, decode_responses=True)
    await client.flushdb()
    yield client
    await client.flushdb()
    await client.aclose()


def _trace() -> str:
    return f"test-{uuid.uuid4()}"


async def test_snapshot_reads_the_hash_shape_the_java_gateway_writes(redis):
    """跨语言契约：Java 初始化写入的字段名/类型必须被 Python 侧原样解析。

    字段名是隐式接口。任一侧改名（tokensUsed → tokens_used）都不会有编译错误，
    只会让 Python 侧每次 ask 抛 BudgetStateInvalid，线上表现为「问答全 500」。
    """
    trace = _trace()
    await redis.hset(f"agent:budget:{trace}", mapping=JAVA_SEEDED_HASH)
    snapshot = await RedisBudgetStore(redis).snapshot(trace)
    assert snapshot.tokens_used == 120
    assert snapshot.tool_calls_made == 1
    assert snapshot.rounds_used == 2
    assert snapshot.token_budget == 8000
    assert snapshot.max_tool_calls == 3
    assert snapshot.max_rounds == 8
    assert snapshot.deadline_at == "2026-12-14T10:00:00Z"


async def test_missing_field_fails_fast_instead_of_defaulting_to_zero(redis):
    """缺字段必须显式失败：静默按 0 处理会让预算形同虚设（无限额度）。"""
    trace = _trace()
    broken = dict(JAVA_SEEDED_HASH)
    del broken["maxRounds"]
    await redis.hset(f"agent:budget:{trace}", mapping=broken)
    with pytest.raises(BudgetStateInvalid):
        await RedisBudgetStore(redis).snapshot(trace)


async def test_tool_call_cap_never_overshoots_under_concurrency(redis):
    """高并发下预算只能 fail-closed，绝不能超发。

    12 路并发争抢 5 个额度：成功次数 ≤ 5，且落库值等于成功次数；竞争耗尽
    WATCH 重试的调用抛 BudgetUnavailable（调用方按 fail-closed 拒绝），
    不允许「重试期间多扣一次」。单 trace 真实并发是 1（同一 agent 顺序执行），
    这里刻意加压验证不变式，而不是断言具体成功数——那会变成测重试时序。
    """
    trace = _trace()
    seed = dict(JAVA_SEEDED_HASH)
    seed["toolCallsMade"] = "0"
    seed["maxToolCalls"] = "5"
    await redis.hset(f"agent:budget:{trace}", mapping=seed)
    stores = [RedisBudgetStore(redis) for _ in range(4)]
    results = await asyncio.gather(
        *[stores[i % len(stores)].consume_tool(trace) for i in range(12)],
        return_exceptions=True,
    )
    ok = [r for r in results if r is True]
    rejected = [r for r in results if r is False]
    errors = [r for r in results if isinstance(r, BaseException)]
    assert all(isinstance(e, BudgetUnavailable) for e in errors), errors
    # consume_tool 的三种合法结局：占比成功 / 触顶返回 False / 竞争耗尽抛 fail-closed。
    # 三者必须覆盖全部 12 路并发，出现第四种返回值说明契约被破坏。
    assert len(ok) + len(rejected) + len(errors) == 12, results
    assert len(ok) <= 5
    # 关键不变式：落库值只能等于真实成功数，绝不能因重试而多扣
    assert int(await redis.hget(f"agent:budget:{trace}", "toolCallsMade")) == len(ok)


async def test_reserve_then_settle_clamps_at_budget_and_reports_overrun(redis):
    trace = _trace()
    await redis.hset(f"agent:budget:{trace}", mapping=JAVA_SEEDED_HASH)
    store = RedisBudgetStore(redis)

    # 已用 120 / 8000：预留 7000 成功，再预留 1000 必须被拒（120+7000+1000 > 8000）
    assert await store.reserve_tokens(trace, 7000) is True
    assert await store.reserve_tokens(trace, 1000) is False

    # 实际只用 500：回冲 6500，落库 620
    settled = await store.settle_tokens(trace, reserved=7000, actual=500)
    assert settled.tokens_used == 620
    assert settled.overrun is False

    # 一次实际用量导致超预算：钳在 8000 并标记 overrun
    settled = await store.settle_tokens(trace, reserved=0, actual=10000)
    assert settled.tokens_used == 8000
    assert settled.overrun is True
    assert await redis.hget(f"agent:budget:{trace}", "tokensUsed") == "8000"


async def test_rate_limit_fixed_window_and_rollover(redis):
    """固定窗口：窗口内恰好放行 limit 次，跨分钟后重新计数（key 含 epoch 分钟）。"""
    now = [1_800_000_000.0]

    def clock():
        from datetime import UTC, datetime

        return datetime.fromtimestamp(now[0], UTC)

    limiter = RedisToolRateLimiter(redis, limit=3, clock=clock)
    user = uuid.uuid4()
    assert [await limiter.allow(user) for _ in range(3)] == [True, True, True]
    assert await limiter.allow(user) is False

    now[0] += 60  # 下一分钟：新 key，计数归零
    assert await limiter.allow(user) is True


async def test_rate_limit_is_atomic_across_instances(redis):
    """两个 limiter 实例并发打满：放行总数不能超过 limit（INCR 原子性）。"""
    limiter_a = RedisToolRateLimiter(redis, limit=5)
    limiter_b = RedisToolRateLimiter(redis, limit=5)
    user = uuid.uuid4()
    results = await asyncio.gather(*[(limiter_a if i % 2 else limiter_b).allow(user) for i in range(20)])
    assert sum(results) == 5


async def test_rate_limit_fails_closed_when_redis_is_unreachable():
    """Redis 不可达时抛 ToolRateLimitUnavailable，由调用方 fail-closed 拒绝工具调用。

    不能用「放行」兜底：限流器是防滥用闸门，降级放行等于闸门失效。
    """
    dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    limiter = RedisToolRateLimiter(dead, limit=5)
    try:
        with pytest.raises((ToolRateLimitUnavailable, RedisConnectionError)):
            await limiter.allow(uuid.uuid4())
    finally:
        await dead.aclose()


async def test_budget_read_fails_closed_when_redis_is_unreachable():
    dead = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    try:
        with pytest.raises(BudgetUnavailable):
            await RedisBudgetStore(dead).snapshot(_trace())
    finally:
        await dead.aclose()
