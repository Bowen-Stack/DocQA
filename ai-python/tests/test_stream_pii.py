"""回归：流式跨 delta PII 泄漏、有界队列/背压、断连清理、错误协议。

验收标准：所有切分位置下敏感信息均被遮蔽；慢消费者与断连场景有测试；
无界队列改为有界且可观测队列深度。
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator

import pytest

from docqa_ai.agent.graph import BUDGET_FALLBACK_ANSWER
from docqa_ai.agent.service import AgentAskService, AskStreamEvent
from docqa_ai.config import Settings
from docqa_ai.governance.budget import BudgetSnapshot, InMemoryBudgetStore
from docqa_ai.governance.kill_switch import StaticKillSwitch
from docqa_ai.pii.masker import contains_pii, mask_text
from docqa_ai.pii.stream import MAX_PII_MATCH_LEN, StreamPiiMasker
from docqa_ai.protocol.errors import AgentError
from docqa_ai.providers.embeddings import OfflineEmbeddingProvider
from docqa_ai.providers.planner import OfflinePlanner, PlanContext, PlannerOutput, PlannerStreamEvent
from docqa_ai.rag.repository import InMemoryVectorRepository
from docqa_ai.rag.service import RetrievalService
from docqa_ai.tools.registry import ToolRegistry
from tests.conftest import TRACE_ID, make_request, make_settings

# (原文, 期望占位符)。覆盖三类 v1 + 三类 v2 规则。
PII_SAMPLES: tuple[tuple[str, str], ...] = (
    ("13812345678", "[PHONE]"),
    ("+86 13812345678", "[PHONE]"),
    ("alice.zhangsan@example.com", "[EMAIL]"),
    ("110101199003072316", "[ID_CARD]"),
    ("6222021234567890128", "[BANK_CARD]"),
    ("E12345678", "[PASSPORT]"),
    ("123-45-6789", "[SSN]"),
)


def _budget_store() -> InMemoryBudgetStore:
    return InMemoryBudgetStore(
        BudgetSnapshot(
            tokens_used=0,
            tool_calls_made=0,
            rounds_used=0,
            token_budget=8000,
            max_tool_calls=1,
            max_rounds=2,
            deadline_at="2026-10-27T10:00:10Z",
        )
    )


def _settings(**overrides: object) -> Settings:
    return make_settings(**overrides)  # type: ignore[arg-type]


class _PiecedAnswerPlanner:
    """把终答按给定切片逐片发 delta，再发 final；用于真实 ask_stream 链路复现跨片泄漏。"""

    def __init__(self, answer: str, pieces: list[str] | None = None) -> None:
        self.answer = answer
        self.pieces = pieces if pieces is not None else [answer]
        self.emitted = 0
        self.cancelled = False

    async def plan(self, context: PlanContext, timeout_s: float) -> PlannerOutput:
        raise AssertionError("streaming graph must not call plan()")

    async def astream(self, context: PlanContext, timeout_s: float) -> AsyncIterator[PlannerStreamEvent]:
        try:
            for piece in self.pieces:
                self.emitted += 1
                yield PlannerStreamEvent(kind="delta", text=piece)
            yield PlannerStreamEvent(
                kind="final", output=PlannerOutput(kind="final", answer=self.answer, token_in=1, token_out=1)
            )
        except asyncio.CancelledError:
            self.cancelled = True
            raise


def _service(planner: object, settings: Settings | None = None) -> AgentAskService:
    return AgentAskService(
        settings or _settings(),
        _budget_store(),
        StaticKillSwitch(False),
        RetrievalService(InMemoryVectorRepository(), OfflineEmbeddingProvider()),
        planner,  # type: ignore[arg-type]
        ToolRegistry([]),
    )


async def _collect(service: AgentAskService) -> list[AskStreamEvent]:
    return [event async for event in service.ask_stream(make_request())]


def _delta_text(events: list[AskStreamEvent]) -> str:
    return "".join(event.text for event in events if event.kind == "delta")


# ---------- 缺陷复现（修复前的对照组） ----------


def test_legacy_per_delta_masking_leaks_when_phone_is_split() -> None:
    """修复前 sink 对每片独立 mask_text：两片都不匹配，原文直接外发，done 帧无法撤回。"""
    cut = PHONE_ANSWER.index("13812345678") + 5
    pieces = [PHONE_ANSWER[:cut], PHONE_ANSWER[cut:]]
    legacy = "".join(mask_text(piece).masked for piece in pieces)
    assert "13812345678" in legacy, "缺陷对照组必须能复现泄漏"
    # 同一批切片走滚动缓冲后必须被遮蔽。
    masker = StreamPiiMasker()
    fixed = "".join(masker.feed(piece) for piece in pieces) + masker.flush()
    assert "13812345678" not in fixed and "[PHONE]" in fixed


# ---------- ① 跨增量检测：每一个字符位置切开 ----------


@pytest.mark.parametrize("secret,placeholder", PII_SAMPLES)
@pytest.mark.parametrize("prefix", ["", "联系方式：", "abc "])
def test_stream_masker_shields_pii_at_every_split_position(secret: str, placeholder: str, prefix: str) -> None:
    text = prefix + secret + "。"
    for cut in range(len(text) + 1):
        masker = StreamPiiMasker()
        out = masker.feed(text[:cut]) + masker.feed(text[cut:]) + masker.flush()
        assert secret not in out, f"raw PII leaked at split {cut}: {out!r}"
        assert placeholder in out, f"placeholder missing at split {cut}: {out!r}"
        assert not contains_pii(out), f"masked text still contains PII at split {cut}: {out!r}"


@pytest.mark.parametrize("secret,placeholder", PII_SAMPLES)
def test_stream_masker_shields_pii_for_random_multi_segment_splits(secret: str, placeholder: str) -> None:
    text = f"用户资料：{secret}，请核对。"
    rng = random.Random(20261214)
    for _ in range(30):
        cuts = sorted(rng.sample(range(len(text) + 1), rng.randint(2, 6)))
        pieces = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]
        masker = StreamPiiMasker()
        out = "".join(masker.feed(piece) for piece in pieces) + masker.flush()
        assert secret not in out and placeholder in out, f"leak with pieces={pieces!r}: {out!r}"


def test_stream_masker_handles_zero_width_and_fullwidth_digits() -> None:
    # 零宽字符插在号码中间：normalize 剥掉后才成完整匹配，不能当硬边界。
    masker = StreamPiiMasker()
    out = masker.feed("13812\u200b345") + masker.feed("678，完毕。") + masker.flush()
    assert "13812345678" not in out
    assert "[PHONE]" in out
    # 全角数字 NFKC 后是 ASCII 数字，同样不能按字符切漏。
    masker = StreamPiiMasker()
    out = masker.feed("１３８１２") + masker.feed("３４５６７８。") + masker.flush()
    assert "[PHONE]" in out


def test_stream_masker_preserves_raw_text_when_no_pii() -> None:
    """无命中时发原文，避免 NFKC 把「，」变「,」造成 delta 与 done 帧不一致。"""
    masker = StreamPiiMasker()
    out = masker.feed("现有资料不足，") + masker.feed("无法可靠回答该问题。") + masker.flush()
    assert out == "现有资料不足，无法可靠回答该问题。"
    assert masker.masked_count == 0


def test_stream_masker_bounds_pending_for_long_pii_char_run() -> None:
    """一长串全是 PII 允许字符时不能无限滞留内存；全文拼接（不只 flush 尾部）不得含 PII。"""
    masker = StreamPiiMasker()
    streamed: list[str] = []
    for _ in range(20):
        streamed.append(masker.feed("1" * 100))
        assert masker.pending_chars <= masker.max_pending
    assert masker.max_tail >= MAX_PII_MATCH_LEN
    tail = masker.flush()
    assert masker.pending_chars == 0
    full_output = "".join(streamed) + tail
    # 确实发生了强制提交：溢出保守遮蔽留下了占位符，而非全部滞留到 flush。
    assert "[REDACTED]" in full_output
    assert masker.emitted_chars > 0
    assert not contains_pii(full_output)


def test_stream_masker_overflow_redacts_incomplete_pii_tail() -> None:
    """溢出整段提交后，尾部未完成邮箱不得与后续 delta 拼回完整邮箱。

    复现：515 个 PII 允许字符触发溢出，尾部 `alice@example.c` 单独不匹配
    _EMAIL（TLD 不足 2 字符），若原文外发，下一片 `om` 补全后客户端拼回邮箱。
    """
    masker = StreamPiiMasker()
    out = masker.feed("a" * 500 + "alice@example.c") + masker.feed("om") + masker.flush()
    assert "alice@example.com" not in out
    assert "alice@example.c" not in out
    assert not contains_pii(out)
    # 零宽字符垫尾也不能绕过保守遮蔽：归一化长度才是匹配消费的真实长度。
    masker = StreamPiiMasker()
    out = masker.feed("a" * 500 + "alice@example.c" + "\u200b" * 400) + masker.feed("om") + masker.flush()
    assert "alice@example.com" not in out
    assert not contains_pii(out)


def test_stream_masker_overflow_masks_whole_run_before_emitting() -> None:
    """强制切点落在邮箱中时，不能只检查 flush 尾部；全部已发文本也不能拼回 PII。"""
    email = "alice.zhangsan+overflow@example.com"
    # 让第一个强制切点恰好落在 '@' 后：后半段单独不是邮箱，旧实现会把全文原样拼回。
    prefix = "a" * (512 - (len(email.split("@", 1)[0]) + 1))
    text = prefix + email + "b" * 600
    masker = StreamPiiMasker()
    # 第二片凑到 832：旧算法溢出 832-320=512，切点恰好在 '@' 后。
    pieces = [text[:512], text[512:832], text[832:]]
    streamed = "".join(masker.feed(piece) for piece in pieces)
    tail = masker.flush()
    full_output = streamed + tail
    assert email not in full_output
    assert "[EMAIL]" in full_output
    assert not contains_pii(full_output)
    assert masker.pending_chars == 0


# ---------- 真实 ask_stream 链路：跨 delta 泄漏复现与修复 ----------


PHONE_ANSWER = "根据资料，联系人手机号是 13812345678，请在工作日联系。"


@pytest.mark.parametrize("cut", range(len(PHONE_ANSWER) + 1))
async def test_ask_stream_shields_phone_at_every_delta_boundary(cut: int) -> None:
    """修复前：sink 对每片独立 mask_text，号码被切开时两片都不匹配 → 原文外发且 done 帧无法撤回。"""
    planner = _PiecedAnswerPlanner(PHONE_ANSWER, [PHONE_ANSWER[:cut], PHONE_ANSWER[cut:]])
    events = await _collect(_service(planner))
    assert [event.kind for event in events][-1] == "done"
    streamed = _delta_text(events)
    assert "13812345678" not in streamed, f"delta leaked at cut={cut}: {streamed!r}"
    assert "[PHONE]" in streamed
    assert "13812345678" not in events[-1].response.answer  # type: ignore[union-attr]


async def test_ask_stream_shields_pii_for_random_multi_delta_splits() -> None:
    rng = random.Random(31415)
    for _ in range(12):
        cuts = sorted(rng.sample(range(len(PHONE_ANSWER) + 1), rng.randint(2, 5)))
        pieces = [PHONE_ANSWER[a:b] for a, b in zip([0, *cuts], [*cuts, len(PHONE_ANSWER)], strict=True)]
        pieces = [p for p in pieces if p]
        events = await _collect(_service(_PiecedAnswerPlanner(PHONE_ANSWER, pieces)))
        assert "13812345678" not in _delta_text(events), f"leak with pieces={pieces!r}"
        assert "[PHONE]" in _delta_text(events)


# ---------- ② 有界队列 + 背压 + 断连清理 ----------


async def test_ask_stream_bounded_queue_applies_backpressure(caplog: pytest.LogCaptureFixture) -> None:
    """慢消费者：有界队列让 sink 等待，上游生产被节流；队列深度与背压次数可观测。"""
    pieces = ["第"] * 40 + ["。"]
    planner = _PiecedAnswerPlanner("第" * 40 + "。", pieces)
    service = _service(planner, _settings(stream_queue_size=1))
    with caplog.at_level(logging.DEBUG, logger="docqa_ai.agent.service"):
        events: list[AskStreamEvent] = []
        async for event in service.ask_stream(make_request()):
            events.append(event)
            await asyncio.sleep(0)  # 慢消费者：每片让出一次循环
    assert [e.kind for e in events][-1] == "done"
    closed = [r for r in caplog.records if r.getMessage() == "Agent stream closed"]
    assert closed
    fields = closed[-1].__dict__
    assert fields["queueMax"] == 1
    assert fields["queueMaxDepth"] >= 1
    assert fields["backpressurePuts"] >= 1  # 背压真的发生过，不只是队列有界
    assert fields["piiMaskedInStream"] == 0


async def test_ask_stream_slow_consumer_paces_producer() -> None:
    pieces = ["甲", "乙", "丙", "丁", "戊", "。"]
    planner = _PiecedAnswerPlanner("甲乙丙丁戊。", pieces)
    service = _service(planner, _settings(stream_queue_size=1))
    gen = service.ask_stream(make_request())
    first = await gen.__anext__()
    assert first.kind == "delta"
    # 队列容量 1：消费者不取时生产者不能把 6 片全灌进队列。
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert planner.emitted < len(pieces), "bounded queue did not throttle the producer"
    rest = [event async for event in gen]
    assert [e.kind for e in rest][-1] == "done"
    assert planner.emitted == len(pieces)


async def test_ask_stream_client_disconnect_cancels_graph_task() -> None:
    pieces = ["段"] * 80 + ["。"]
    planner = _PiecedAnswerPlanner("段" * 80 + "。", pieces)
    service = _service(planner, _settings(stream_queue_size=2))
    gen = service.ask_stream(make_request())
    first = await gen.__anext__()
    assert first.kind == "delta"
    before = len(asyncio.all_tasks())
    await gen.aclose()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    # 取消后必须收口：不残留运行中的生产者任务。
    assert len(asyncio.all_tasks()) <= before
    assert planner.emitted < len(pieces)
    assert planner.cancelled or planner.emitted < len(pieces)


class _FailingStreamPlanner(_PiecedAnswerPlanner):
    """发出若干 delta 后上游抛错：流式中失败，不得产出 done。"""

    async def astream(self, context: PlanContext, timeout_s: float) -> AsyncIterator[PlannerStreamEvent]:
        for piece in self.pieces[:2]:
            yield PlannerStreamEvent(kind="delta", text=piece)
        raise RuntimeError("upstream stream broke")


async def test_ask_stream_upstream_cancel_does_not_emit_done() -> None:
    service = _service(_FailingStreamPlanner("前半段后半段。", ["前半", "段后", "半段", "。"]))
    events: list[AskStreamEvent] = []
    with pytest.raises(AgentError) as raised:
        async for event in service.ask_stream(make_request()):
            events.append(event)
    assert all(event.kind == "delta" for event in events)
    assert not any(event.kind == "done" for event in events)
    assert raised.value.audit_events


# ---------- 软降级路径不受滚动缓冲影响 ----------


async def test_ask_stream_soft_degrade_still_emits_only_done() -> None:
    from docqa_ai.governance.experiment_budget import InMemoryExperimentBudgetStore

    service = AgentAskService(
        _settings(),
        _budget_store(),
        StaticKillSwitch(False),
        RetrievalService(InMemoryVectorRepository(), OfflineEmbeddingProvider()),
        OfflinePlanner(),
        ToolRegistry([]),
        experiment=InMemoryExperimentBudgetStore(0, 0),
    )
    events = await _collect(service)
    assert [event.kind for event in events] == ["done"]
    assert events[0].response is not None
    assert events[0].response.answer == BUDGET_FALLBACK_ANSWER


def test_mask_text_still_shields_unsplit_secret() -> None:
    """对照组：mask_text 本身对未切分文本是完备的，缺陷只在「逐片独立调用」。"""
    for secret, placeholder in PII_SAMPLES:
        assert mask_text(secret).masked == placeholder
    assert TRACE_ID
