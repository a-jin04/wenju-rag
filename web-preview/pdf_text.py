"""Bounded, local PDF text extraction; the physical page ordinal never collapses."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module, util
from io import BytesIO
import os
from pathlib import Path
import struct
import sys
import zlib

from local_manual import MAX_SOURCE_BYTES, fixed_windows_path
from wenju import Rejected, need, tokens

MAX_PDF_BYTES = 12_000_000
MAX_PDF_PAGES = 160
MAX_PDF_LINES = 16_000
MAX_LINE_CHARS = 12_000
MAX_STREAM_BYTES = 8_000_000
DEPENDENCY_VERSION = "7.4.2"
ROOT = Path(__file__).resolve().parent
CONTROL_CHARS = {code: None for code in (*range(32), 127) if code not in {9, 10, 13}}


class PdfError(ValueError):
    """User-facing failures with no private paths or PDF content."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PageSpan:
    """The 1-based range in the extracted text, or a reason it has no range."""

    number: int
    state: str
    first: int = 0
    last: int = 0

    def contains(self, line: int) -> bool:
        return self.first > 0 and self.first <= line <= self.last


@dataclass(frozen=True)
class ParsedPDF:
    pages: tuple[PageSpan, ...]
    index_text: bytes


def selected_pdf_bytes(path: Path) -> tuple[Path, bytes]:
    if path.suffix.casefold() != ".pdf":
        raise PdfError("format", "请选择 .pdf 文件。")
    safe = fixed_windows_path(path)
    name = safe.name
    if not (0 < len(name) <= 220 and all(ord(c) >= 32 and ord(c) != 127 and c not in "/\\:" for c in name)):
        raise PdfError("name", "文件名无法用于本机引用，请改用普通文件名。")
    if not safe.is_file():
        raise PdfError("unavailable", "找不到可读取的 PDF 文件。")
    size = safe.stat().st_size
    if size > MAX_PDF_BYTES:
        raise PdfError("file_limit", "PDF 文件超过 12 MB。请拆成几个文件后分别导入。")
    with safe.open("rb") as fh:
        data = fh.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise PdfError("file_limit", "PDF 文件超过 12 MB。请拆成几个文件后分别导入。")
    return safe, data


def candidate_pypdf():
    """Load only the pinned package in this candidate; DOCX/MD do not need it."""
    try:
        placed = os.environ.get("WENJU_PREVIEW_PDF_SITE")
        chosen = Path(placed) if placed else ROOT / "_deps" / "pdf"
        need(chosen.is_absolute(), "pdf_site_must_be_an_explicit_absolute_directory")
        directory = fixed_windows_path(chosen)
        entry = fixed_windows_path(directory / "pypdf" / "__init__.py")
        sys.path.insert(0, str(directory))
        try:
            spec = util.find_spec("pypdf")
            need(spec is not None and spec.origin and Path(spec.origin) == entry,
                 "pypdf_not_from_candidate")
            lib = import_module("pypdf")
        finally:
            sys.path.pop(0)
        need(getattr(lib, "__version__", None) == DEPENDENCY_VERSION, "pypdf_version_not_pinned")
        return lib
    except (ImportError, OSError, ValueError, Rejected):
        raise PdfError("dependency", "PDF 解析组件未就绪。请为这个预览指定现有的隔离 pypdf 7.4.2 目录（不会自动安装）；DOCX 和 Markdown 仍可用。") from None


def parse_pdf(raw: bytes) -> ParsedPDF:
    if not raw:
        raise PdfError("empty_file", "PDF 文件是空的。请选择有效的 PDF。")
    if len(raw) > MAX_PDF_BYTES:
        raise PdfError("file_limit", "PDF 文件超过 12 MB。请拆分后再导入。")
    if not raw.startswith(b"%PDF-"):
        raise PdfError("invalid_pdf", "这不是可识别的 PDF，或者文件已损坏。改后缀不能转换格式。")

    lib = candidate_pypdf()

    class RefuseEncryptedPDF(lib.PdfReader):
        # pypdf 7.4.2 normally probes the empty password during construction.
        # Reject on the library's encryption hook instead: we do not open any
        # encrypted page or try any password, including the empty password.
        def _handle_encryption(self, password):
            raise PdfError("encrypted", "这个 PDF 已加密，当前不读取加密 PDF。请选择原本就不加密的副本。")

    limits = lib.Configuration().with_overwrites(
        jbig2dec_binary=None, maximum_declared_stream_length=MAX_PDF_BYTES,
        array_based_stream_maximum_output_length=MAX_STREAM_BYTES,
        zlib_maximum_output_length=MAX_STREAM_BYTES, lzw_maximum_output_length=MAX_STREAM_BYTES,
        ascii85_maximum_output_length=MAX_STREAM_BYTES, brotli_maximum_output_length=MAX_STREAM_BYTES,
        run_length_maximum_output_length=MAX_STREAM_BYTES, jbig2_maximum_output_length=MAX_STREAM_BYTES,
        stream_decoding_work_maximum_length=3 * MAX_STREAM_BYTES, stream_parsing_work_maximum_count=350_000,
        page_tree_maximum_entries=1024, page_tree_maximum_depth=48, page_tree_maximum_page_entries=100_000,
        xform_maximum_invocations_per_extraction=512,
    )
    spans: list[PageSpan] = []
    index_rows: list[str] = []
    byte_count = 0
    physical = 0
    try:
        with lib.apply_configuration(limits), BytesIO(raw) as stream, RefuseEncryptedPDF(
            stream, strict=True, root_object_recovery_limit=1000,
            xref_stream_maximum_entries=100_000, xref_rebuild_maximum_entries=100_000,
        ) as reader:
            if reader.is_encrypted:  # Fail closed if library initialization changes.
                raise PdfError("encrypted", "这个 PDF 已加密，当前不读取加密 PDF。")
            page_count = len(reader.pages)
            if not page_count:
                raise PdfError("no_text", "这个 PDF 没有可提取文字：文件没有页面。")
            if page_count > MAX_PDF_PAGES:
                raise PdfError("page_limit", f"PDF 有 {page_count} 页，超过 {MAX_PDF_PAGES} 页上限。请拆分后再导入。")
            for physical, page in enumerate(reader.pages, 1):
                text = page.extract_text(extraction_mode="plain").translate(CONTROL_CHARS)
                rows = [clean for line in text.splitlines() if (clean := line.strip())]
                if not rows:
                    spans.append(PageSpan(physical, "no_text"))
                elif not any(tokens(line) for line in rows):
                    spans.append(PageSpan(physical, "not_searchable"))
                else:
                    if len(index_rows) + len(rows) > MAX_PDF_LINES or any(len(row) > MAX_LINE_CHARS for row in rows):
                        raise PdfError("text_limit", "PDF 提取文字的行数或单行长度超过上限。请拆分后再导入。")
                    byte_count += sum(len(row.encode("utf-8")) + 1 for row in rows)
                    if byte_count > MAX_SOURCE_BYTES:
                        raise PdfError("text_limit", "PDF 提取的文字超过 1 MB，未导入。请拆分后再试。")
                    first = len(index_rows) + 1
                    index_rows.extend(rows)
                    spans.append(PageSpan(physical, "indexed", first, len(index_rows)))
    except PdfError:
        raise
    except lib.errors.LimitReachedError:
        raise PdfError("parse_limit", "PDF 的内部结构超出本机解析上限，未导入。可尝试从原软件重新导出。") from None
    except (lib.errors.PyPdfError, lib.errors.DependencyError, OSError, EOFError,
            ValueError, LookupError, TypeError, AttributeError, ArithmeticError,
            RecursionError, NotImplementedError, struct.error, zlib.error):
        location = f"第 {physical} 页的文字层" if physical else "文件结构"
        raise PdfError("parse_failed", f"无法解析 PDF {location}，文件可能损坏或结构暂不支持。没有建立索引。") from None

    if not index_rows:
        if any(span.state == "not_searchable" for span in spans):
            raise PdfError("no_searchable_text", "提取到了文字，但没有当前可检索的字词。请检查文字层或改用 DOCX / Markdown。")
        raise PdfError("no_text", "未提取到 PDF 文字。若是纯扫描件或图片，本版不做 OCR。可以改用带文字层的 PDF、DOCX 或 Markdown。")
    return ParsedPDF(tuple(spans), ("\n".join(index_rows) + "\n").encode("utf-8"))
