from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from docqa_ai.parse_worker.parser import ParsedPage
from docqa_ai.providers.tokens import estimate_tokens

_BREAKS = ("\n\n", "\n", "。", "！", "？", ". ", "! ", "? ", "；", "; ", " ")
_BLANKS = re.compile(r"\n{3,}")
_TRAILING_SPACE = re.compile(r"[ \t]+\n")
_MARKDOWN_HEADING = re.compile(r"^#{1,6}\s+\S")
_SECTION_HEADING = re.compile(r"^(?:第[0-9一二三四五六七八九十百千万]+[章节篇部]|[一二三四五六七八九十]+[、.．])\s*\S*")
_NUMBERED_HEADING = re.compile(r"^\d+(?:\.\d+)*[、.．\s]\s*\S+")
_SENTENCE_END = frozenset("。！？!?；;\n")


@dataclass(frozen=True)
class TextChunk:
    index: int
    content: str
    page_no: int | None
    token_count: int


def chunk_document(
    pages: Sequence[ParsedPage],
    *,
    chunk_size: int = 800,
    overlap: int = 100,
    strategy: Literal["legacy", "semantic"] = "legacy",
) -> list[TextChunk]:
    """Split pages into ordered, overlapping chunks of at most ``chunk_size`` characters.

    ``legacy`` 保持既有滚动窗口字节行为；``semantic`` 是显式 opt-in 的层级切分，
    依次优先标题/段落、句子、字符边界。两种策略共用同一组大小/重叠约束。
    """

    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be non-negative and smaller than chunk_size")
    if strategy not in ("legacy", "semantic"):
        raise ValueError(f"unknown chunk strategy: {strategy}")

    chunks: list[TextChunk] = []
    index = 0
    for page in pages:
        text = _normalize(page.text)
        if not text:
            continue
        contents = _legacy_contents(text, chunk_size, overlap)
        if strategy == "semantic":
            contents = _semantic_contents(text, chunk_size, overlap)
        for content in contents:
            chunks.append(
                TextChunk(
                    index=index,
                    content=content,
                    page_no=page.page_no,
                    token_count=estimate_tokens(content),
                )
            )
            index += 1
    return chunks


def _legacy_contents(text: str, chunk_size: int, overlap: int) -> list[str]:
    """旧实现原样保留；默认策略不得因 semantic 新增而改变索引结果。"""
    contents: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        if end < len(text):
            end = _break_point(text, start, end)
        content = text[start:end].strip()
        if content:
            contents.append(content)
        if end >= len(text):
            break
        start = max(end - overlap, start + (end - start) // 2, start + 1)
    return contents


def _semantic_contents(text: str, chunk_size: int, overlap: int) -> list[str]:
    units: list[str] = []
    for section in _sections(text):
        if len(section) <= chunk_size:
            units.append(section)
            continue
        lines = section.splitlines()
        heading = lines[0].strip() if lines and _is_heading(lines[0].strip()) else ""
        body = "\n".join(lines[1:] if heading else lines).strip()
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", body) if part.strip()]
        for position, paragraph in enumerate(paragraphs):
            block = f"{heading}\n{paragraph}" if heading and position == 0 else paragraph
            units.extend(_sentences_or_characters(block, chunk_size))
    return _pack_units(units, chunk_size, overlap)


def _sections(text: str) -> list[str]:
    """标题开启一个 section；没有标题时全文作为一个 section 再按段落降级。"""
    lines = text.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if _is_heading(line.strip())]
    if not starts:
        return [text]
    sections: list[str] = []
    if starts[0] > 0:
        prefix = "".join(lines[: starts[0]]).strip()
        if prefix:
            sections.append(prefix)
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        section = "".join(lines[start:end]).strip()
        if section:
            sections.append(section)
    return sections


def _is_heading(line: str) -> bool:
    return bool(
        _MARKDOWN_HEADING.match(line)
        or _SECTION_HEADING.match(line)
        or (len(line) <= 80 and _NUMBERED_HEADING.match(line))
    )


def _sentences_or_characters(text: str, chunk_size: int) -> list[str]:
    if len(text) <= chunk_size:
        return [text]
    sentences: list[str] = []
    start = 0
    for index, char in enumerate(text):
        if char not in _SENTENCE_END:
            continue
        piece = text[start : index + 1].strip()
        if piece:
            sentences.append(piece)
        start = index + 1
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    units: list[str] = []
    for sentence in sentences:
        # 单句仍超限时才使用字符硬边界，保证任何输入都能前进。
        units.extend(sentence[index : index + chunk_size] for index in range(0, len(sentence), chunk_size))
    return units


def _pack_units(units: Sequence[str], chunk_size: int, overlap: int) -> list[str]:
    contents: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current} {unit}" if current else unit
        if len(candidate) <= chunk_size:
            current = candidate
            continue
        if current:
            contents.append(current)
        prefix = current[-overlap:] if current and overlap else ""
        # 给新 unit 留位；overlap 是上限而不是为了凑数拆碎新句。
        room = chunk_size - len(unit) - (1 if prefix else 0)
        prefix = prefix[-room:] if prefix and room > 0 else ""
        current = f"{prefix} {unit}" if prefix else unit
    if current:
        contents.append(current)
    return contents


def _normalize(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _TRAILING_SPACE.sub("\n", normalized)
    normalized = _BLANKS.sub("\n\n", normalized)
    return normalized.strip()


def _break_point(text: str, start: int, hard_end: int) -> int:
    search_from = start + max(1, (hard_end - start) // 2)
    best = start
    window = text[search_from:hard_end]
    for separator in _BREAKS:
        position = window.rfind(separator)
        if position < 0:
            continue
        candidate = search_from + position + len(separator)
        if candidate > best:
            best = candidate
    return best if best > start else hard_end
