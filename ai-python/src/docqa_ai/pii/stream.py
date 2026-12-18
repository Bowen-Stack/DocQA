"""流式跨 delta PII 脱敏：延迟发射边界，而不是先发后补。

`mask_text` 对单段文本是完备的，但流式下每个 delta 独立调用会漏掉「被切在两片之间」
的敏感串（例如 `13812` + `345678`：两片各自都不匹配 `_PHONE`，拼起来才是手机号）。
已发出的 SSE delta 不可撤回，所以只能**延迟发射**：维护一个滚动缓冲，只把
「不会再与后续字符组成敏感串」的前缀发出去。

判定依据来自 `masker.py` 的正则字符类：任何 PII 匹配都只可能由下面的字符集构成
（经过 `normalize` 的 NFKC + 零宽剥离之后）：

- ASCII 字母数字：EMAIL 本地/域名、PASSPORT 首字母、ID_CARD 末位 X/x
- `.` `_` `%` `+` `-` `@`：EMAIL、SSN、PHONE 的 `+86-` 前缀
- 空白：`_PHONE` 里 `[\\s-]?` 允许 `86` 与号码之间存在一个空白

因此**任何不属于该集合的字符都是硬边界**：正则匹配是连续子串，不可能跨越它。
找到缓冲里最后一个硬边界，其左侧（含该边界字符）就是终局文本，可以安全地
`mask_text` 后发射；右侧全是潜在 PII 前缀，留到下一片或 `flush`。

这套边界法比「固定长度窗口」好在中日韩正文里每个汉字都是边界，首字节延迟接近 0；
固定窗口则会把每个答案都压住 N 个字符才吐。对「一长串全是 PII 允许字符」的极端
输入（模型吐 base64 / 长数字），`max_pending` 提供有界兜底：没有硬边界可供安全
切分时，整段一次 `mask_text` 后发射并清空缓冲。但整段提交仍可能把一条**未完成**
的敏感串留在发射尾部（如 `alice@example.c`，下一片 `om` 才补全），所以溢出提交
还要把尾部潜在 PII 连续段的最后 `MAX_PII_MATCH_LEN - 1` 个字符保守替换为
`[REDACTED]`——跨切点匹配在已发射一侧最多消费这么多字符，遮掉它们才能保证
「全文拼接无 PII」。宁可多发 masked / 保守遮蔽，不发可拼回原文的片段。

停手信号：完整 DLP 策略、多语言识别、正则体系重构后置。
"""

from __future__ import annotations

import string
from dataclasses import dataclass, field

from docqa_ai.pii.masker import mask_text, normalize

__all__ = ["StreamPiiMasker", "PII_ALLOWED_CHARS", "MAX_PII_MATCH_LEN"]

# RFC 5321/5322 的上界：local-part 64 + '@' + domain 255 = 320。
# 其余模式都远小于它（PHONE 最长 15、BANK_CARD 19、ID_CARD 18、SSN 11、PASSPORT 9）。
MAX_PII_MATCH_LEN = 320

# 任何 PII 正则匹配能消费的字符全集（normalize 之后）。
PII_ALLOWED_CHARS = frozenset(string.ascii_letters + string.digits + "._%+-@" + " \t\n\r\f\v")

# 缓冲上限。max_tail 保留为兼容配置与公开观测约束，但不再作为强拆位置：
# 任何字符切点都可能把一条 PII 分成「各自不匹配、拼接后匹配」的两段。
_DEFAULT_MAX_PENDING = 512
_DEFAULT_MAX_TAIL = MAX_PII_MATCH_LEN


def _is_pii_char(ch: str) -> bool:
    """该字符（经 mask_text 的 normalize 之后）能否出现在某条 PII 匹配内部。

    在**原始**文本上判边界，发射时才能保留原文：全角数字 `１` 归一成 `1` 属于
    PII 允许字符，不能当边界（否则全角手机号被切开就会漏）；全角逗号 `，` 归一成
    `,` 不属于任何模式，是硬边界。零宽字符归一后为空串——它能插在 PII 中间，
    `mask_text` 会剥掉它再匹配，所以同样不能当边界。
    """
    normalized = normalize(ch)
    if not normalized:
        return True
    return all(c in PII_ALLOWED_CHARS or c.isspace() for c in normalized)


@dataclass
class StreamPiiMasker:
    """逐 delta 脱敏器；`feed` 返回可安全发射的文本，`flush` 吐出尾部。

    观测字段：`emitted_chars`（发射字符数）、`masked_count`（遮蔽命中数）、
    `pending_chars`（当前滞留缓冲长度）、`max_pending`（滞留峰值）。
    """

    max_pending: int = _DEFAULT_MAX_PENDING
    max_tail: int = _DEFAULT_MAX_TAIL
    _pending: str = field(default="", init=False, repr=False)
    emitted_chars: int = field(default=0, init=False)
    masked_count: int = field(default=0, init=False)
    max_pending_seen: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.max_tail < MAX_PII_MATCH_LEN:
            raise ValueError(f"max_tail must be >= {MAX_PII_MATCH_LEN} to avoid splitting a PII match")
        if self.max_pending <= self.max_tail:
            raise ValueError("max_pending must be greater than max_tail")

    @property
    def pending_chars(self) -> int:
        return len(self._pending)

    def _commit(self, text: str) -> str:
        if not text:
            return ""
        result = mask_text(text)
        # 无命中时必须发**原文**：mask_text 的 NFKC 会把「，」变成「,」，
        # 而 done 帧只在命中时取 masked，否则保留原文。两边口径一致才不会出现
        # 「delta 拼起来 != done.answer」这类看似无害、实则破坏客户端拼接的偏差。
        emitted = result.masked if result.count else text
        self.masked_count += result.count
        self.emitted_chars += len(emitted)
        return emitted

    def feed(self, delta: str) -> str:
        """吃进一片增量，返回可立即发射的（已脱敏）文本；可能为空串。"""
        buf = self._pending + delta
        # 从尾部倒扫，找最后一个硬边界；其右侧全是潜在 PII 前缀。
        cut = 0
        for i in range(len(buf) - 1, -1, -1):
            if not _is_pii_char(buf[i]):
                cut = i + 1
                break
        safe, pending = buf[:cut], buf[cut:]
        # 有界兜底：无硬边界的超长串不能无限滞留，也不能从 PII 字符中间强拆
        # 后把两段原文分别外发。整段一次脱敏提交，并对尾部潜在 PII 段保守遮蔽。
        if len(pending) > self.max_pending:
            self.max_pending_seen = max(self.max_pending_seen, len(pending))
            self._pending = ""
            return self._commit_overflow(safe + pending)
        self._pending = pending
        self.max_pending_seen = max(self.max_pending_seen, len(pending))
        return self._commit(safe)

    def _commit_overflow(self, text: str) -> str:
        """溢出提交：整段 mask_text 后，还要保守遮蔽尾部潜在 PII 连续段。

        整段提交只解决「完整敏感串被强拆」；若缓冲尾部是**未完成**的敏感串
        （如 `alice@example.c`，下一片 `om` 才补全），整段 mask_text 不命中、
        原文外发后仍会与后续 delta 拼回 PII。跨切点匹配在已发射一侧最多消费
        `MAX_PII_MATCH_LEN - 1` 个（归一化后）字符，且必须是已发射文本的后缀、
        落在尾部 PII 连续段内——把这段遮成 `[REDACTED]`（`]` 是硬边界）即阻断
        一切拼接还原。宁可保守多遮，不发可拼回原文的片段。
        """
        result = mask_text(text)
        emitted = result.masked if result.count else text
        self.masked_count += result.count
        end = len(emitted)
        start = end
        covered = 0
        while start > 0 and _is_pii_char(emitted[start - 1]):
            # 按归一化长度计数：零宽字符归一后为空，可能大量垫在敏感串尾部，
            # 按原始字符数截断会遮不够；NFKC 展开字符只会多遮，方向安全。
            covered += len(normalize(emitted[start - 1]))
            start -= 1
            if covered >= MAX_PII_MATCH_LEN - 1:
                break
        if start < end:
            emitted = emitted[:start] + "[REDACTED]"
        self.emitted_chars += len(emitted)
        return emitted

    def flush(self) -> str:
        """流结束：尾部不再有后续字符，可以终局脱敏并发射。"""
        pending, self._pending = self._pending, ""
        return self._commit(pending)
