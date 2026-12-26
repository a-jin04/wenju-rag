"""Connect PDF text and physical page numbers to the local SQLite reader."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from local_manual import NODE_NAME, create_only, fixed_windows_path, import_file, opened, read_markdown
from pdf_text import MAX_PDF_PAGES, PageSpan, PdfError, parse_pdf, selected_pdf_bytes
from model_context import pdf_model_context
from term_lookup import MatchReason, identifier_codes, read_with_fallback
from thin_reader import ERRORS, Citation, Document, ImportView, LocalReader, SearchView, SourceView, Turn
from wenju import digest, need

PDF_ORIGINAL = "original.pdf"
PDF_EXTRACTED = "extracted.md"
PDF_INDEX = "sqlite-library"


@dataclass(frozen=True)
class PdfDocument(Document):
    index_sha: str
    pages: tuple[PageSpan, ...]

    def physical_pages(self, state: str) -> tuple[int, ...]:
        return tuple(p.number for p in self.pages if p.state == state)

    def coverage(self) -> dict:
        return {
            "numbering": "physical_page_1_based",
            "total_pages": len(self.pages),
            "indexed_pages": list(self.physical_pages("indexed")),
            "no_text_pages": list(self.physical_pages("no_text")),
            "not_searchable_pages": list(self.physical_pages("not_searchable")),
        }


@dataclass(frozen=True)
class PdfCitation(Citation):
    physical_page: int

    @property
    def anchor(self) -> str:
        return f"第 {self.physical_page} 页"


@dataclass(frozen=True)
class PdfTurn(Turn):
    document: PdfDocument
    citations: tuple[PdfCitation, ...]
    reasons: tuple[MatchReason, ...]


@dataclass(frozen=True)
class PdfImportView(ImportView):
    problem: str | None = None


def _listed(pages: tuple[int, ...]) -> str:
    head = "、".join(map(str, pages[:8]))
    return f"第 {head} 页" + (f"等（共 {len(pages)} 页）" if len(pages) > 8 else "")


def pdf_scope(document: PdfDocument) -> str:
    note = []
    without = document.physical_pages("no_text")
    if without:
        note.append(f"{_listed(without)}未提取到文字")
    unsupported = document.physical_pages("not_searchable")
    if unsupported:
        note.append(f"{_listed(unsupported)}的文字当前无法检索")
    normal = "只读可提取的文字层，不做 OCR。"
    if note:
        return "只索引了部分页面：" + "；".join(note) + "。未索引内容不会被搜到。" + normal
    return normal


def _span_for(document: PdfDocument, number: int) -> PageSpan:
    page = next((item for item in document.pages if item.contains(number)), None)
    need(page is not None, "pdf_line_unmapped_to_original_page")
    return page


class PdfReaderSupport(LocalReader):
    """Extra format handlers; Markdown's base methods stay unchanged."""

    def select_pdf(self, candidate: Path) -> ImportView:
        try:
            # Reject paths outside this reader before checking any ancestors.
            need(candidate.is_absolute() and ".." not in candidate.parts
                 and candidate.is_relative_to(self.upload_root), "pdf_upload_outside_its_cache")
            source, raw = selected_pdf_bytes(candidate)
            parsed = parse_pdf(raw)
            home = fixed_windows_path(self.library_root / uuid4().hex, last_may_be_missing=True)
            home.mkdir(exist_ok=False)
            create_only(home / PDF_ORIGINAL, raw)
            create_only(home / PDF_EXTRACTED, parsed.index_text)
            checked = import_file(home / PDF_EXTRACTED, home / PDF_INDEX)
            index_sha = digest(parsed.index_text)
            need(checked["source_sha256"] == index_sha and checked["state"] == "imported", "pdf_index_not_bound")
            doc = PdfDocument(home, source.name, digest(raw), index_sha, parsed.pages)
        except PdfError as exc:
            return PdfImportView("import_failed", f"导入失败：{exc}", problem=exc.code)
        except ERRORS:
            return PdfImportView("import_failed", "导入失败：未能读取本机 PDF 或建立索引。", problem="local_import_failed")
        indexed = len(doc.physical_pages("indexed"))
        return PdfImportView("ready",
                             f"已导入：{doc.name}。已索引 {indexed} / {len(doc.pages)} 页。"
                             f"{pdf_scope(doc)}出处按 PDF 文件中的物理页序编号。",
                             document=doc)

    def _bound_pdf(self, document: PdfDocument):
        need(document.library.is_absolute() and ".." not in document.library.parts
             and document.library.parent == self.library_root, "pdf_library_outside_owned_root")
        home = fixed_windows_path(document.library)
        need(home.is_dir() and {p.name for p in home.iterdir()} == {PDF_ORIGINAL, PDF_EXTRACTED, PDF_INDEX},
             "unknown_pdf_library")
        _, original = selected_pdf_bytes(home / PDF_ORIGINAL)
        need(digest(original) == document.sha, "pdf_snapshot_changed")
        _, raw = read_markdown(home / PDF_EXTRACTED)
        need(digest(raw) == document.index_sha, "pdf_extracted_text_changed")
        _, index, profile, receipt = opened(home / PDF_INDEX)
        need(receipt["source_sha256"] == document.index_sha, "pdf_index_changed")
        lines = raw.decode("utf-8").splitlines()
        end = 0
        # Page ranges are frozen from parsing the original input at import,
        # held in the server/CLI state and never inferred from SQLite row order.
        need(1 <= len(document.pages) <= MAX_PDF_PAGES, "pdf_page_count_changed")
        for physical, span in enumerate(document.pages, 1):
            need(span.number == physical, "pdf_page_number_changed")
            if span.state == "indexed":
                need(span.first == end + 1 and span.first <= span.last <= len(lines), "pdf_page_range_changed")
                end = span.last
            else:
                need(span.state in {"no_text", "not_searchable"}
                     and span.first == span.last == 0, "pdf_unindexed_page_has_text")
        need(end == len(lines), "pdf_index_text_not_mapped")
        return index, profile, lines

    def _lookup_pdf(self, document: PdfDocument, query: str, *, require_same_ids=False,
                    evidence_filter=None,inherit_model=False) -> SearchView:
        index, profile, lines = self._bound_pdf(document)
        model=pdf_model_context(lines,document.pages) if inherit_model and len(identifier_codes(query))==1 else None
        result = read_with_fallback(index,profile,query,require_same_ids=require_same_ids,
                                    evidence_filter=evidence_filter,model_context=model,english_bridge_lines=lines if inherit_model else None)
        if result.state == "invalid_request":
            return SearchView("invalid_query", "请输入非空的检索词，最多 500 字符、64 个不同词。")
        if result.state == "no_citable_excerpt":
            extra = result.note + " " if result.note else ""
            return SearchView("no_citable_excerpt",
                              "本轮没在已索引的 PDF 文字层找到可引用的原文。"
                              "可以试试资料里的原词；没搜到不等于文件里没有。"
                              f"{extra}{pdf_scope(document)}")
        if result.state != "excerpts_available":
            return SearchView("execution_failed", "检索失败：没能核对 PDF 索引或原文，请尝试重新导入。")
        refs, reasons = [], []
        for hit in result.matches:
            entry = hit.entry
            line = entry["line_start"]
            need(entry["file"] == NODE_NAME and type(line) is int and 1 <= line <= len(lines)
                 and entry["line_end"] == line and entry["source_sha256"] == document.index_sha
                 and entry["excerpt"] == lines[line - 1]
                 and entry["excerpt_sha256"] == digest(entry["excerpt"]), "pdf_excerpt_not_in_snapshot")
            span = _span_for(document, line)
            refs.append(PdfCitation(line, entry["excerpt"], entry["excerpt_sha256"], span.number))
            reasons.append(hit.reason)
        need(bool(refs), "no_verified_pdf_excerpts")
        note = " " + result.note if result.note else ""
        summary = ("找到一处字词匹配较少的原文线索，请核对出处；这不是答案。"
                   if result.weak else f"找到 {len(refs)} 条可定位到 PDF 页码的原文（不是模型回答）。")
        return SearchView("excerpts_available", summary + note + pdf_scope(document),
                          PdfTurn(document, query, uuid4().hex, tuple(refs), tuple(reasons)))

    def _source_pdf(self, document: PdfDocument, turn: Turn | None, query: str | None,
                    key: str | None) -> SourceView:
        if (not isinstance(turn, PdfTurn) or turn.document != document
                or turn.query != query or not isinstance(key, str)):
            return SourceView("stale_selection", "这条引用已失效，请从本轮结果重新选择。")
        ref = next((ref for i, ref in enumerate(turn.citations) if turn.choice(i) == key), None)
        if ref is None:
            return SourceView("stale_selection", "这条引用已失效，请从本轮结果重新选择。")
        try:
            _, _, lines = self._bound_pdf(document)
            need(type(ref.line) is int and 1 <= ref.line <= len(lines), "pdf_anchor_out_of_range")
            page = _span_for(document, ref.line)
            need(ref.physical_page == page.number and lines[ref.line - 1] == ref.excerpt
                 and digest(ref.excerpt) == ref.sha, "pdf_excerpt_does_not_match_page")
            lo, hi = max(page.first, ref.line - 3), min(page.last, ref.line + 3)
            # Taking context from the same page matters: an omitted physical
            # page must not accidentally make text from its neighbor look local.
            body = "\n".join(("▶ " if line_no == ref.line else "  ") + lines[line_no - 1]
                             for line_no in range(lo, hi + 1))
            if lo > page.first:
                body = "…\n" + body
            if hi < page.last:
                body += "\n…"
        except ERRORS:
            return SourceView("execution_failed", "PDF 原文页码核对失败，未显示这条引用；请重新导入。")
        return SourceView("located", f"{document.name} · {ref.anchor}（文件页序，▶ 为命中摘录）", body)
