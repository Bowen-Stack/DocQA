from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass
from pathlib import PurePath
from xml.etree import ElementTree

from docx import Document
from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError, PdfReadError, PyPdfError

from docqa_ai.logging_setup import log_event
from docqa_ai.parse_worker.errors import (
    ENCRYPTED,
    INVALID_DOCUMENT,
    TOO_LARGE,
    UNSUPPORTED_TYPE,
    ParseJobError,
)
from docqa_ai.parse_worker.ocr import NoopOcrProvider, OcrProvider

LOGGER = logging.getLogger(__name__)

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
TEXT = "text/plain"

_SUFFIXES = {".pdf": PDF, ".docx": DOCX, ".pptx": PPTX, ".txt": TEXT, ".md": TEXT}
_SLIDE = re.compile(r"^ppt/slides/slide([0-9]+)\.xml$")

_EMPTY = "文档中没有可提取的文本。"
_CORRUPT = "文档内容无法解析，请重新上传。"
_DEFAULT_MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024


def _format_size(limit_bytes: int) -> str:
    """Render a byte limit in human-readable form without losing the exact bound."""

    if limit_bytes >= 1024 * 1024 and limit_bytes % (1024 * 1024) == 0:
        return f"{limit_bytes // (1024 * 1024)}MiB"
    if limit_bytes >= 1024 and limit_bytes % 1024 == 0:
        return f"{limit_bytes // 1024}KiB"
    return f"{limit_bytes} 字节"


@dataclass(frozen=True)
class ParsedPage:
    text: str
    page_no: int | None


@dataclass(frozen=True)
class ParsedDocument:
    pages: tuple[ParsedPage, ...]

    @property
    def char_count(self) -> int:
        return sum(len(page.text) for page in self.pages)


class DocumentParser:
    """PDF/PPTX/DOCX/TXT text extraction with sanitized, contract-ready failures."""

    def __init__(
        self,
        *,
        max_chars: int = 2_000_000,
        max_pages: int = 500,
        max_uncompressed_bytes: int = _DEFAULT_MAX_UNCOMPRESSED_BYTES,
        max_file_bytes: int | None = None,
        ocr: OcrProvider | None = None,
    ) -> None:
        if max_chars <= 0 or max_pages <= 0 or max_uncompressed_bytes <= 0:
            raise ValueError("parser limits must be positive")
        self._max_chars = max_chars
        self._max_pages = max_pages
        self._max_uncompressed_bytes = max_uncompressed_bytes
        self._max_file_bytes = max_file_bytes
        self._ocr = ocr or NoopOcrProvider()

    def _too_large_uncompressed(self) -> ParseJobError:
        return ParseJobError(
            TOO_LARGE,
            f"文档解压后超过 {_format_size(self._max_uncompressed_bytes)} 上限，无法建立索引。",
            retryable=False,
        )

    def _too_large_pages(self) -> ParseJobError:
        return ParseJobError(
            TOO_LARGE,
            f"文档页数超过 {self._max_pages} 页上限，无法建立索引。",
            retryable=False,
        )

    def _too_large_chars(self) -> ParseJobError:
        return ParseJobError(
            TOO_LARGE,
            f"文档文本超过 {self._max_chars} 字符上限，无法建立索引。",
            retryable=False,
        )

    def parse(self, data: bytes, content_type: str, file_name: str) -> ParsedDocument:
        if not data:
            raise ParseJobError(INVALID_DOCUMENT, _EMPTY, retryable=False)
        if self._max_file_bytes is not None and len(data) > self._max_file_bytes:
            raise ParseJobError(
                TOO_LARGE,
                f"文件超过 {_format_size(self._max_file_bytes)} 上限，无法建立索引。",
                retryable=False,
            )
        kind = self._detect(content_type, file_name)
        if kind == PDF:
            document = self._parse_pdf(data)
        elif kind == DOCX:
            document = self._parse_docx(data)
        elif kind == PPTX:
            document = self._parse_pptx(data)
        else:
            document = self._parse_text(data)
        if not any(page.text.strip() for page in document.pages):
            raise ParseJobError(INVALID_DOCUMENT, _EMPTY, retryable=False)
        return document

    @staticmethod
    def _detect(content_type: str, file_name: str) -> str:
        normalized = (content_type or "").split(";", 1)[0].strip().lower()
        if normalized in {PDF, DOCX, PPTX, TEXT}:
            return normalized
        suffix = PurePath(file_name or "").suffix.lower()
        if suffix in _SUFFIXES:
            return _SUFFIXES[suffix]
        raise ParseJobError(UNSUPPORTED_TYPE, "仅支持 PDF、PPTX、DOCX 和 TXT。", retryable=False)

    def _parse_pdf(self, data: bytes) -> ParsedDocument:
        # pypdf 自带解压与结构上限；这里把它的所有输出长度上限统一到配置值，
        # 超过上限时抛 LimitReachedError，再由下面映射为「文件过大」而不是「文档损坏」。
        limit = self._max_uncompressed_bytes
        with apply_configuration(
            zlib_maximum_output_length=limit,
            lzw_maximum_output_length=limit,
            run_length_maximum_output_length=limit,
            brotli_maximum_output_length=limit,
            jbig2_maximum_output_length=limit,
            array_based_stream_maximum_output_length=limit,
            image_maximum_buffer_size=limit,
            maximum_declared_stream_length=limit,
            stream_decoding_work_maximum_length=max(limit * 3, limit),
        ):
            return self._parse_pdf_with_limits(data)

    def _parse_pdf_with_limits(self, data: bytes) -> ParsedDocument:
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
        except LimitReachedError as exc:
            raise self._too_large_uncompressed() from exc
        except (PdfReadError, PyPdfError, ValueError, OSError) as exc:
            raise ParseJobError(INVALID_DOCUMENT, _CORRUPT, retryable=False) from exc
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception as exc:  # noqa: BLE001 - cryptography backends raise many types
                raise ParseJobError(ENCRYPTED, "无法解析加密的 PDF，请先解除密码保护。", retryable=False) from exc
            if getattr(unlocked, "value", unlocked) == 0:
                raise ParseJobError(ENCRYPTED, "无法解析加密的 PDF，请先解除密码保护。", retryable=False)
        try:
            page_count = len(reader.pages)
        except LimitReachedError as exc:
            raise self._too_large_uncompressed() from exc
        except PyPdfError as exc:
            raise ParseJobError(INVALID_DOCUMENT, _CORRUPT, retryable=False) from exc
        if page_count > self._max_pages:
            raise self._too_large_pages()
        pages: list[ParsedPage] = []
        total = 0
        for page_no, page in enumerate(reader.pages, start=1):
            try:
                text = page.extract_text() or ""
            except LimitReachedError as exc:
                raise self._too_large_uncompressed() from exc
            except Exception as exc:  # noqa: BLE001 - malformed PDF internals vary by parser
                raise ParseJobError(INVALID_DOCUMENT, _CORRUPT, retryable=False) from exc
            total += len(text)
            self._check_size(total)
            pages.append(ParsedPage(text=text, page_no=page_no))

        # 扫描件 / 图片型 PDF：文本层为空时走 OCR 兜底（默认 Noop，行为与旧版一致）。
        if not any(page.text.strip() for page in pages) and self._ocr.enabled:
            pages = self._ocr_pdf(data, page_count=len(pages))
        return ParsedDocument(pages=tuple(pages))

    def _ocr_pdf(self, data: bytes, *, page_count: int) -> list[ParsedPage]:
        """文本层全空时，把整份 PDF 交给 OCR provider 识别，逐页重建 ParsedPage。"""
        try:
            recognized = self._ocr.recognize(data)
        except Exception as exc:  # noqa: BLE001 - OCR 引擎异常不得外泄为解析契约
            raise ParseJobError(INVALID_DOCUMENT, _EMPTY, retryable=False) from exc
        if not isinstance(recognized, list) or len(recognized) != page_count:
            # OCR 返回页数与 PDF 实际页数不一致视为识别失败，退回「无文本」。
            return [ParsedPage(text="", page_no=i) for i in range(1, page_count + 1)]
        total = 0
        pages: list[ParsedPage] = []
        for page_no, text in enumerate(recognized, start=1):
            text = text or ""
            total += len(text)
            self._check_size(total)
            pages.append(ParsedPage(text=text, page_no=page_no))
        return pages

    def _parse_docx(self, data: bytes) -> ParsedDocument:
        self._check_zip(data)
        try:
            document = Document(io.BytesIO(data))
        except Exception as exc:  # noqa: BLE001 - python-docx wraps zip/xml failures inconsistently
            raise ParseJobError(INVALID_DOCUMENT, _CORRUPT, retryable=False) from exc
        lines = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        text = "\n".join(lines)
        self._check_size(len(text))
        return ParsedDocument(pages=(ParsedPage(text=text, page_no=None),))

    def _parse_pptx(self, data: bytes) -> ParsedDocument:
        archive = self._open_zip(data)
        with archive:
            slides: list[tuple[int, str]] = []
            for name in archive.namelist():
                match = _SLIDE.fullmatch(name)
                if match:
                    slides.append((int(match.group(1)), name))
            slides.sort()
            if len(slides) > self._max_pages:
                raise self._too_large_pages()
            pages: list[ParsedPage] = []
            total = 0
            for slide_no, name in slides:
                try:
                    raw = self._read_zip_member(archive, name)
                    root = ElementTree.fromstring(raw)
                except (ElementTree.ParseError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
                    raise ParseJobError(INVALID_DOCUMENT, _CORRUPT, retryable=False) from exc
                lines = [node.text for node in root.iter() if node.tag.endswith("}t") and node.text]
                text = "\n".join(line for line in lines if line.strip())
                total += len(text)
                self._check_size(total)
                pages.append(ParsedPage(text=text, page_no=slide_no))
        if pages and not any(page.text.strip() for page in pages):
            # 纯图片/扫描 PPTX 仍需走现有 DOC-VALIDATION-004 失败契约，但必须留下
            # 可告警的审计信号，避免运营侧把「有页但 0 字」误当成普通空文件。
            log_event(
                LOGGER,
                logging.WARNING,
                "PPTX contains slides but no extractable text",
                step="parse",
                eventType="PPTX_EMPTY_TEXT",
                errorCode=INVALID_DOCUMENT,
                pageCount=len(pages),
                status="rejected",
            )
        return ParsedDocument(pages=tuple(pages))

    def _parse_text(self, data: bytes) -> ParsedDocument:
        text: str | None = None
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None or "\x00" in text:
            raise ParseJobError(INVALID_DOCUMENT, "文档编码无法识别，请转换为 UTF-8 后重新上传。", retryable=False)
        self._check_size(len(text))
        return ParsedDocument(pages=(ParsedPage(text=text, page_no=None),))

    def _open_zip(self, data: bytes) -> zipfile.ZipFile:
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise ParseJobError(INVALID_DOCUMENT, _CORRUPT, retryable=False) from exc
        total_uncompressed = 0
        for info in archive.infolist():
            if info.file_size > self._max_uncompressed_bytes:
                archive.close()
                raise self._too_large_uncompressed()
            total_uncompressed += info.file_size
            if total_uncompressed > self._max_uncompressed_bytes:
                archive.close()
                raise self._too_large_uncompressed()
        return archive

    def _check_zip(self, data: bytes) -> None:
        with self._open_zip(data):
            pass

    def _read_zip_member(self, archive: zipfile.ZipFile, name: str) -> bytes:
        """Read one member with a hard cap on the actual decompressed length.

        The central-directory ``file_size`` can be forged; reading through a bounded loop
        guarantees a single member can never expand past the configured uncompressed limit.
        """

        with archive.open(name) as handle:
            data = handle.read(self._max_uncompressed_bytes + 1)
        if len(data) > self._max_uncompressed_bytes:
            raise self._too_large_uncompressed()
        return data

    def _check_size(self, total_chars: int) -> None:
        if total_chars > self._max_chars:
            raise self._too_large_chars()
