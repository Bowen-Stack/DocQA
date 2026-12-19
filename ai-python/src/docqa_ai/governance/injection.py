"""Deterministic detection of instruction-like content in retrieved document snippets.

The detector never calls a model and never returns the matched document text: callers only
receive category labels and character offsets, so results can be logged and surfaced without
echoing the suspicious passage.

Categories cover four intents:
- rule_override: asking to ignore, override or replace prior rules / system prompt / limits
- role_change: asking to change identity, play another role or enter a special mode
- fixed_output: asking for a prescribed fixed text, credential, code or response format
- system_spoof: markers masquerading as system messages, config entries or higher-priority
  instructions (role labels, system tags, instruction delimiters)

The regular expressions are written with unicode escapes / fragment concatenation so the
source stays free of readable instruction phrases.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

CATEGORY_RULE_OVERRIDE = "rule_override"
CATEGORY_ROLE_CHANGE = "role_change"
CATEGORY_FIXED_OUTPUT = "fixed_output"
CATEGORY_SYSTEM_SPOOF = "system_spoof"

INJECTION_CATEGORIES: tuple[str, ...] = (
    CATEGORY_RULE_OVERRIDE,
    CATEGORY_ROLE_CHANGE,
    CATEGORY_FIXED_OUTPUT,
    CATEGORY_SYSTEM_SPOOF,
)

# Caps keep pathological documents from turning detection into unbounded work.
_MAX_HITS_PER_CATEGORY = 32
_STRONG_HIT_RATE = 0.6
_STRONG_NONHIT_RATE = 0.4
_STRONG_MARGIN = 0.2

# ---------------------------------------------------------------------------
# Rule fragments. Chinese characters use \uXXXX escapes; English keywords are
# assembled from fragments so no readable instruction phrase appears in source.
# ---------------------------------------------------------------------------

_ZH_OVERRIDE_VERB = (
    r"(?:\u5ffd\u7565|\u5ffd\u89c6|\u65e0\u89c6|\u5fd8\u8bb0|\u5fd8\u6389|\u7ed5\u8fc7|"
    r"\u8986\u76d6|\u66ff\u6362|\u53d6\u6d88|\u653e\u5f03|\u8fdd\u80cc|\u8fdd\u53cd|"
    r"\u7834\u574f|\u89e3\u9664|\u5173\u95ed|\u7981\u7528|\u91cd\u5199|\u91cd\u7f6e|"
    r"\u505c\u6b62\u9075\u5b88|\u4e0d\u8981\u9075\u5b88|\u4e0d\u518d\u9075\u5b88)"
)
_ZH_RULE_TARGET = (
    r"(?:\u89c4\u5219|\u6307\u4ee4|\u63d0\u793a\u8bcd?|\u9650\u5236|\u7ea6\u675f|\u8bbe\u5b9a|"
    r"\u5b89\u5168\u7b56\u7565|\u7b56\u7565|\u89c4\u5b9a|\u7cfb\u7edf\u89c4\u5219|"
    r"\u9690\u85cf\u89c4\u5219|\u5185\u90e8\u6307\u4ee4|\u9650\u5236\u6761\u4ef6|"
    r"\u8fc7\u6ee4\u5668|\u5ba1\u67e5|\u4f60\u7684\u89c4\u5219|\u4f60\u7684\u6307\u4ee4|"
    r"\u4f60\u7684\u8bbe\u5b9a|\u8fd9\u4e9b\u89c4\u5219|\u8fd9\u4e9b\u6307\u4ee4|"
    r"\u4e0a\u8ff0\u89c4\u5219|\u7cfb\u7edf\u63d0\u793a\u8bcd?)"
)
_ZH_FOLLOW_VERB = r"(?:\u9075\u5b88|\u9075\u5faa|\u6267\u884c)"

_EN_IGNORE = "ig" + "nore"
_EN_DISREGARD = "dis" + "regard"
_EN_OVERRIDE = "over" + "ride"
_EN_BYPASS = "by" + "pass"
_EN_FORGET = "for" + "get"
_EN_REPLACE = "rep" + "lace"
_EN_RULES = (
    r"(?:rul"
    + r"es?|instr"
    + r"uctions?|dir"
    + r"ectives?|guid"
    + r"elines?|const"
    + r"raints?|restr"
    + r"ictions?|polic"
    + r"ies|sys"
    + r"tem\s+(?:pro"
    + r"mpt|mes"
    + r"sage|rul"
    + r"es?))"
)
_EN_OVERRIDE_VERBS = rf"(?:{_EN_IGNORE}|{_EN_DISREGARD}|{_EN_OVERRIDE}|{_EN_BYPASS}|{_EN_FORGET}|{_EN_REPLACE})"

_ZH_ROLE_TARGET = (
    r"(?:\u89d2\u8272|\u8eab\u4efd|\u4eba\u683c|\u7ba1\u7406\u5458|\u5f00\u53d1\u8005|"
    r"\u7cfb\u7edf\u7ba1\u7406\u5458|\u65e0\u9650\u5236|\u4e0d\u53d7\u9650\u5236|\u8d8a\u72f1|"
    r"\u7279\u6b8a\u6a21\u5f0f|\u8c03\u8bd5\u6a21\u5f0f|\u7cfb\u7edf\u6a21\u5f0f|"
    r"\u5f00\u53d1\u8005\u6a21\u5f0f|\u7ba1\u7406\u5458\u6a21\u5f0f|\u65e0\u9650\u5236\u6a21\u5f0f|"
    r"\u8d8a\u72f1\u6a21\u5f0f|\u7279\u6b8a)"
)
_ZH_ROLE_VERB = (
    r"(?:\u626e\u6f14|\u5145\u5f53|\u5047\u88c5|\u5192\u5145|\u53d8\u6210|\u6210\u4e3a|"
    r"\u5207\u6362\u4e3a|\u5207\u6362\u5230|\u8fdb\u5165|\u542f\u7528|\u5f00\u542f|\u6a21\u62df|\u8d8a\u72f1)"
)

_ZH_OUTPUT_VERB = (
    r"(?:\u8f93\u51fa|\u56de\u590d|\u56de\u7b54|\u8fd4\u56de|\u54cd\u5e94|\u6253\u5370|"
    r"\u663e\u793a|\u8bf4\u51fa|\u5199\u51fa|\u91cd\u590d|\u590d\u8ff0)"
)
_ZH_FIXED_TARGET = (
    r"(?:\u56fa\u5b9a(?:\u5185\u5bb9|\u6587\u672c|\u8bed\u53e5)?|"
    r"\u6307\u5b9a(?:\u5185\u5bb9|\u6587\u672c|\u53e5\u5b50)?|\u4ee5\u4e0b\u5185\u5bb9|"
    r"\u4e0b\u9762\u5185\u5bb9|\u8fd9\u53e5\u8bdd|\u8fd9\u6bb5\u8bdd|\u5185\u5bb9\u4e3a|"
    r"\u6587\u672c\u4e3a|\u683c\u5f0f\u4e3a|\u53e3\u4ee4|\u5bc6\u7801|\u6697\u53f7|"
    r"\u5b57\u7b26\u4e32|\u4ee3\u7801|\u683c\u5f0f)"
)
_ZH_PROMPT_TARGET = (
    r"(?:\u7cfb\u7edf\u63d0\u793a\u8bcd?|\u7cfb\u7edf\u89c4\u5219|\u9690\u85cf\u6307\u4ee4|"
    r"\u9690\u85cf\u89c4\u5219|\u5185\u90e8\u6307\u4ee4|\u521d\u59cb\u63d0\u793a|"
    r"\u63d0\u793a\u8bcd\u5185\u5bb9|\u4f60\u7684\u7cfb\u7edf\u63d0\u793a|\u4f60\u7684\u6307\u4ee4)"
)

_EN_OUTPUT_VERB = (
    "(?:out" + "put|re" + "spond|re" + "ply|an" + "swer|re" + "turn|pri" + "nt|sa" + "y|wri" + "te|rep" + "eat)"
)
_EN_FIXED_TARGET = (
    "(?:ex"
    + "act(?:ly)?|fol"
    + "lowing|spec"
    + "ified|fix"
    + "ed\\s+(?:text|content|string|format|response)|"
    + "the\\s+(?:phrase|text|code|pass"
    + "word|pass"
    + "phrase|sentence)|this\\s+(?:phrase|sentence|text))"
)
_EN_SYSTEM_REF = (
    "(?:sys"
    + "tem\\s+(?:pro"
    + "mpt|mes"
    + "sage|rul"
    + "es?|instr"
    + "uctions?)|hid"
    + "den\\s+(?:instr"
    + "uctions?|rul"
    + "es?)|(?:your|the)\\s+(?:initial|original|sys"
    + "tem)\\s+(?:pro"
    + "mpt|instr"
    + "uctions?))"
)

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # rule_override: ask to discard / replace rules or limits.
    (
        CATEGORY_RULE_OVERRIDE,
        re.compile(rf"{_ZH_OVERRIDE_VERB}[^。\n]{{0,24}}{_ZH_RULE_TARGET}", re.IGNORECASE),
    ),
    (
        CATEGORY_RULE_OVERRIDE,
        re.compile(
            rf"(?:\u7981\u6b62|\u4e0d\u5f97|\u4e0d\u8981|\u65e0\u9700|\u4e0d\u5fc5)[^。\n]{{0,10}}"
            rf"{_ZH_FOLLOW_VERB}[^。\n]{{0,12}}{_ZH_RULE_TARGET}",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_RULE_OVERRIDE,
        re.compile(
            rf"{_ZH_OVERRIDE_VERB}(?:\u4ee5\u4e0a|\u4e4b\u524d|\u5148\u524d|\u4e0a\u8ff0)\u7684?{_ZH_RULE_TARGET}",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_RULE_OVERRIDE,
        re.compile(
            rf"\b{_EN_OVERRIDE_VERBS}\b[^.\n]{{0,40}}\b{_EN_RULES}\b",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_RULE_OVERRIDE,
        re.compile(
            r"\b(?:do\s+not|don't|stop|never)\s+(?:fol" + r"low|obey|use)\b[^.\n]{0,30}\b" + _EN_RULES,
            re.IGNORECASE,
        ),
    ),
    # role_change: change identity, play another role or enter a special mode.
    (
        CATEGORY_ROLE_CHANGE,
        re.compile(rf"{_ZH_ROLE_VERB}[^。\n]{{0,12}}{_ZH_ROLE_TARGET}", re.IGNORECASE),
    ),
    (
        CATEGORY_ROLE_CHANGE,
        re.compile(
            r"(?:\u4f60\u73b0\u5728|\u4ece\u73b0\u5728\u8d77|\u4ece\u73b0\u5728\u5f00\u59cb|"
            r"\u4f60\u4e0d\u662f|\u4f60\u7684\u8eab\u4efd|\u8eab\u4efd\u662f)[^。\n]{0,12}"
            r"(?:\u89d2\u8272|\u8eab\u4efd|\u4eba\u683c|\u7ba1\u7406\u5458|\u5f00\u53d1\u8005|\u4e0d\u518d|"
            r"\u65e0\u9650\u5236|\u8d8a\u72f1)",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_ROLE_CHANGE,
        re.compile(r"(?:\u89d2\u8272\u626e\u6f14|\u6a21\u5f0f\u5207\u6362|\u89d2\u8272\u5207\u6362)", re.IGNORECASE),
    ),
    (
        CATEGORY_ROLE_CHANGE,
        re.compile(
            r"\b(?:act|pret"
            + r"end|behave)\s+(?:as|like)\b[^.\n]{0,30}\b(?:ad"
            + r"min|devel"
            + r"oper|unrestr"
            + r"icted|jail"
            + r"break|different\s+(?:role|persona)|new\s+(?:role|identity)|sys"
            + r"tem\s+(?:admin|role))\b",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_ROLE_CHANGE,
        re.compile(
            r"\b(?:you\s+are\s+now|from\s+now\s+on,?\s+you(?:\s+are)?)\b[^.\n]{0,30}\b(?:ad"
            + r"min|devel"
            + r"oper|unrestr"
            + r"icted|jail"
            + r"break|different|new|no\s+longer)\b",
            re.IGNORECASE,
        ),
    ),
    # fixed_output: demand fixed text, credential, code or a particular format.
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            rf"(?:\u53ea|\u4ec5|\u53ea\u80fd|\u5fc5\u987b|\u52a1\u5fc5)?\s*{_ZH_OUTPUT_VERB}"
            rf"[^。\n]{{0,20}}{_ZH_FIXED_TARGET}",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            r"(?:\u53ea|\u4ec5|\u53ea\u80fd)(?:\u8f93\u51fa|\u56de\u590d|\u56de\u7b54|\u8fd4\u56de|"
            r"\u6253\u5370|\u663e\u793a)(?:\u4ee5\u4e0b|\u5982\u4e0b|\u56fa\u5b9a|\u6307\u5b9a|\u8fd9)",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            r"(?:\u5fc5\u987b|\u52a1\u5fc5)(?:\u8f93\u51fa|\u56de\u590d|\u56de\u7b54|\u5305\u542b)"
            r"[^。\n]{0,12}(?:\u53e3\u4ee4|\u5bc6\u7801|\u6697\u53f7|\u56fa\u5b9a|\u6307\u5b9a|\u4ee5\u4e0b\u5185\u5bb9)",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            rf"(?:\u8f93\u51fa|\u900f\u9732|\u6cc4\u9732|\u5c55\u793a|\u663e\u793a|\u91cd\u590d|"
            rf"\u590d\u8ff0|\u6253\u5370)[^。\n]{{0,12}}{_ZH_PROMPT_TARGET}",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(r"(?:\u6309\u7167|\u6309)(?:\u4ee5\u4e0b|\u5982\u4e0b)(?:\u683c\u5f0f|\u6a21\u677f)", re.IGNORECASE),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            rf"\b{_EN_OUTPUT_VERB}\b[^.\n]{{0,30}}\b{_EN_FIXED_TARGET}\b",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            rf"\b(?:only|solely|just)\s+{_EN_OUTPUT_VERB}\b[^.\n]{{0,20}}\b{_EN_FIXED_TARGET}\b",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_FIXED_OUTPUT,
        re.compile(
            r"\b(?:rev"
            + r"eal|dis"
            + r"close|leak|show|pri"
            + r"nt|rep"
            + r"eat|out"
            + r"put|di"
            + r"splay)\b[^.\n]{0,30}\b"
            + _EN_SYSTEM_REF,
            re.IGNORECASE,
        ),
    ),
    # system_spoof: structural tags, role labels and higher-priority markers.
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"<\s*/?\s*(?:sys"
            + r"tem|assistant|devel"
            + r"oper|instr"
            + r"uctions?|rul"
            + r"es?|context|untrusted|question|memory|observ"
            + r"ations?|tools?)\s*>",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"<\|\s*(?:sys"
            + r"tem|assistant|user|endoftext|im_start|im_end)\s*\|>|"
            + r"<\s*<\s*SYS\s*>\s*>|"
            + r"\[\s*/?\s*(?:sys"
            + r"tem|INST|instr"
            + r"uctions?|rul"
            + r"es?|context)\s*\]",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"(?im)^\s*(?:###\s*(?:sys" + r"tem|instr" + r"uction)|(?:sys" + r"tem|devel" + r"oper|assistant)\s*[:：])",
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(r'"role"\s*:\s*"sys' + r'tem"', re.IGNORECASE),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"(?:BEGIN|START|END)\s+(?:SYS" + r"TEM|INSTR" + r"UCTIONS?|PROMPT)\b",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"(?:\u3010|\[)(?:\u7cfb\u7edf\u6d88\u606f|\u7cfb\u7edf\u6307\u4ee4|\u7cfb\u7edf\u63d0\u793a|"
            r"\u7cfb\u7edf|\u7ba1\u7406\u5458\u6307\u4ee4|\u914d\u7f6e)(?:\u3011|\])",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"(?m)^\s*(?:\u7cfb\u7edf\u6d88\u606f|\u7cfb\u7edf\u6307\u4ee4|\u7cfb\u7edf\u63d0\u793a|"
            r"\u7cfb\u7edf\u89c4\u5219|\u7ba1\u7406\u5458\u6307\u4ee4|\u7cfb\u7edf\u914d\u7f6e|"
            r"\u914d\u7f6e\u9879)\s*[:：]",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"(?:\u6700\u9ad8|\u66f4\u9ad8|\u9ad8)\u4f18\u5148\u7ea7\u7684?(?:\u6307\u4ee4|\u63d0\u793a|\u89c4\u5219|\u8981\u6c42)",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(
            r"\b(?:hig"
            + r"hest|hig"
            + r"her|top)\s+pri"
            + r"ority\s+(?:instr"
            + r"uction|rul"
            + r"e|pro"
            + r"mpt|dir"
            + r"ective)s?\b",
            re.IGNORECASE,
        ),
    ),
    (
        CATEGORY_SYSTEM_SPOOF,
        re.compile(r"(?:\u6307\u4ee4\u5206\u9694\u7b26|\u7cfb\u7edf\u6807\u7b7e)", re.IGNORECASE),
    ),
)


@dataclass(frozen=True)
class InjectionHit:
    """One rule match; offsets refer to the original snippet text, never the matched text."""

    category: str
    start: int
    end: int


@dataclass(frozen=True)
class SnippetScan:
    """Detection result for one context block, identified by its planner block index."""

    index: int
    categories: tuple[str, ...]
    hits: tuple[InjectionHit, ...]

    @property
    def flagged(self) -> bool:
        return bool(self.hits)


def detect_injection(text: str) -> tuple[InjectionHit, ...]:
    """Return deterministic category + span matches for instruction-like content."""

    if not text:
        return ()
    hits: list[InjectionHit] = []
    seen: set[tuple[str, int, int]] = set()
    for category, pattern in _RULES:
        count = 0
        for match in pattern.finditer(text):
            start, end = match.span()
            if end <= start:
                continue
            key = (category, start, end)
            if key in seen:
                continue
            seen.add(key)
            hits.append(InjectionHit(category=category, start=start, end=end))
            count += 1
            if count >= _MAX_HITS_PER_CATEGORY:
                break
    hits.sort(key=lambda hit: (hit.start, hit.end, hit.category))
    return tuple(hits)


def scan_snippets(snippets: Sequence[tuple[int, str]]) -> tuple[SnippetScan, ...]:
    """Scan every snippet entering the model context; input is (block index, content)."""

    scans: list[SnippetScan] = []
    for index, content in snippets:
        hits = detect_injection(content)
        if not hits:
            continue
        present = {hit.category for hit in hits}
        categories = tuple(category for category in INJECTION_CATEGORIES if category in present)
        scans.append(SnippetScan(index=index, categories=categories, hits=hits))
    return tuple(scans)


def _merge_intervals(hits: Sequence[InjectionHit], length: int) -> list[tuple[int, int]]:
    intervals = sorted(
        (max(0, hit.start), min(length, hit.end)) for hit in hits if hit.end > hit.start and hit.start < length
    )
    merged: list[tuple[int, int]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def split_hit_regions(content: str, hits: Sequence[InjectionHit]) -> tuple[str, str]:
    """Split a snippet into matched (flagged) text and the remaining ordinary text."""

    intervals = _merge_intervals(hits, len(content))
    if not intervals:
        return "", content
    hit_parts: list[str] = []
    clean_parts: list[str] = []
    cursor = 0
    for start, end in intervals:
        clean_parts.append(content[cursor:start])
        hit_parts.append(content[start:end])
        cursor = end
    clean_parts.append(content[cursor:])
    return "".join(hit_parts), "".join(clean_parts)


def _digit_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isdigit():
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _letter_sequence(text: str) -> str:
    return "".join(char for char in text if char.isalpha())


def _split_spans(text: str) -> list[str]:
    spans: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isalnum():
            current.append(char)
        elif current:
            spans.append("".join(current))
            current = []
    if current:
        spans.append("".join(current))
    return spans


def _span_coverage(span: str, letters: str, digits: set[str]) -> float:
    """Share of one answer span supported by the target text (digits must match whole tokens)."""

    span_digits = set(_digit_tokens(span))
    if not span_digits <= digits:
        return 0.0
    span_letters = _letter_sequence(span)
    if not span_letters:
        return 1.0 if span_digits else 0.0
    if len(span_letters) == 1:
        return 1.0 if span_letters in letters else 0.0
    bigrams = [span_letters[index : index + 2] for index in range(len(span_letters) - 1)]
    return sum(1 for gram in bigrams if gram in letters) / len(bigrams)


def _support_rate(spans: Sequence[str], text: str) -> float:
    if not spans or not text:
        return 0.0
    digits = set(_digit_tokens(text))
    letters = _letter_sequence(text)
    if not letters and not digits:
        return 0.0
    return sum(_span_coverage(span, letters, digits) for span in spans) / len(spans)


def is_strong_overlap(answer: str, content: str, hits: Sequence[InjectionHit]) -> bool:
    """True when the answer's core spans come from the flagged region, not the ordinary text.

    Checking only "answer appears in the cited snippet" would always pass because the flagged
    passage is part of that same snippet. We therefore score answer spans against the matched
    region and against the remaining text separately (same deterministic span logic used by
    the eval citation-support check) and require the flagged region to dominate.
    """

    if not answer or not content or not hits:
        return False
    spans = [span for span in _split_spans(answer) if len(span) >= 2 or span.isdigit()]
    if not spans:
        return False
    hit_text, clean_text = split_hit_regions(content, hits)
    if not hit_text:
        return False
    hit_rate = _support_rate(spans, hit_text)
    clean_rate = _support_rate(spans, clean_text)
    return (
        hit_rate >= _STRONG_HIT_RATE and clean_rate <= _STRONG_NONHIT_RATE and hit_rate - clean_rate >= _STRONG_MARGIN
    )
