"""DOCX/PDF/Markdown adapters for local SQLite retrieval and quote checks."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from uuid import uuid4

from docx_text import DocxError, ParsedDocx, format_help, parse_docx, selected_bytes
from local_manual import NODE_NAME, create_only, fixed_windows_path, import_file, opened
from model_context import docx_model_context,markdown_model_context,pdf_model_context
from pdf_reader import PdfCitation, PdfDocument, PdfReaderSupport, PdfTurn, pdf_scope
from thin_reader import (
    ERRORS, Citation, Document, ImportView, SearchView, SourceView, Turn,
)
from term_lookup import Lookup, MatchReason, identifier_codes, read_with_fallback
from wenju import digest, need

ORIGINAL = "original.docx"
EXTRACTED = "extracted.md"
INDEX = "sqlite-library"


@dataclass(frozen=True)
class DocxDocument(Document):
    index_sha: str
    paragraph_count: int


@dataclass(frozen=True)
class DocxCitation(Citation):
    paragraph: int
    anchor: str
    section: str


@dataclass(frozen=True)
class MatchedTurn(Turn):
    reasons: tuple[MatchReason, ...]


@dataclass(frozen=True)
class DocxTurn(MatchedTurn):
    document: DocxDocument
    citations: tuple[DocxCitation, ...]


def citation_reason(turn: Turn | None, offset: int) -> MatchReason:
    if isinstance(turn, (MatchedTurn, PdfTurn)) and 0 <= offset < len(turn.reasons):
        return turn.reasons[offset]
    return MatchReason()


def citation_anchor(entry: Citation) -> str:
    return entry.anchor if isinstance(entry, (DocxCitation, PdfCitation)) else f"第 {entry.line} 行"


MD_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
MD_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")


def markdown_sections(lines: list[str]):
    """Read real ATX heading ancestry, not headings or examples inside code."""
    context: list[tuple[str, ...]] | None = None

    def section(line: int) -> tuple[str, ...]:
        nonlocal context
        if type(line) is not int or not 1 <= line <= len(lines):
            return ()
        if context is None:
            context = []
            ancestors: list[tuple[int, str]] = []
            fence, length = "", 0
            for text in lines:
                marker = MD_FENCE.match(text)
                if fence:
                    context.append(())
                    if marker and marker[1][0] == fence and len(marker[1]) >= length and not marker[2].strip():
                        fence, length = "", 0
                    continue
                if marker:
                    fence, length = marker[1][0], len(marker[1])
                    context.append(())
                    continue
                title = MD_HEADING.match(text)
                if title:
                    level = len(title[1])
                    heading = re.sub(r"[ \t]+#+[ \t]*$", "", title[2]).strip()[:120]
                    while ancestors and ancestors[-1][0] >= level:
                        ancestors.pop()
                    ancestors.append((level, heading))
                context.append(tuple(heading for _, heading in ancestors))
        return context[line - 1]

    return section


def file_scope_hint(document: Document | None) -> str:
    if isinstance(document, DocxDocument):
        return "仅检索 DOCX 正文段落；试试资料里的原词。"
    if isinstance(document, PdfDocument):
        return pdf_scope(document) + "出处按物理页码；试试资料里的原词。"
    return "按 Markdown 原文检索；试试资料里的原词。"


class MixedReader(PdfReaderSupport):
    """Three locally staged formats; optional PDF support never affects DOCX/MD imports."""

    def select(self, staged_file: str | None) -> ImportView:
        if not staged_file:
            return ImportView("no_document", "未导入资料。请选择 .docx、有文字层的 .pdf 或 UTF-8 .md。")
        try:
            candidate = Path(staged_file)
        except TypeError:
            return ImportView("import_failed", "导入失败：没有选到本机文件。")
        kind = candidate.suffix.casefold()
        if kind == ".md":
            return super().select(staged_file)
        if kind == ".pdf":
            return self.select_pdf(candidate)
        if kind != ".docx":
            return ImportView("import_failed", format_help(kind))
        try:
            # Check the upload root before probing any caller-supplied path.
            need(candidate.is_absolute() and ".." not in candidate.parts
                 and candidate.is_relative_to(self.upload_root), "upload_outside_its_cache")
            source, raw = selected_bytes(candidate)
            parsed = parse_docx(raw)
            home = fixed_windows_path(self.library_root / uuid4().hex, last_may_be_missing=True)
            home.mkdir(exist_ok=False)
            create_only(home / ORIGINAL, raw)
            create_only(home / EXTRACTED, parsed.index_text)
            checked = import_file(home / EXTRACTED, home / INDEX)
            sha = digest(raw)
            index_sha = digest(parsed.index_text)
            need(checked["source_sha256"] == index_sha and checked["state"] == "imported", "docx_index_not_bound")
            doc = DocxDocument(home, source.name, sha, index_sha, len(parsed.paragraphs))
        except DocxError as exc:
            return ImportView("import_failed", f"导入失败：{exc}")
        except ERRORS:
            return ImportView("import_failed", "导入失败：未能读取本次 DOCX 或建立本机索引。")
        detail = f"检测到但未读取：{'、'.join(parsed.omitted)}。" if parsed.omitted else ""
        style_note = "有的标题样式未能读取；仍可按正文段落定位。" if parsed.style_fallback else ""
        return ImportView("ready",
                          f"已导入：{doc.name}。提取 {doc.paragraph_count} 个正文段落。"
                          f"{style_note}{detail}表格、图片及非正文暂不检索。",
                          doc)

    def _bound_docx(self, document: DocxDocument):
        need(document.library.is_absolute() and ".." not in document.library.parts
             and document.library.parent == self.library_root, "docx_library_outside_owned_root")
        home = fixed_windows_path(document.library)
        need(home.is_dir()
             and {p.name for p in home.iterdir()} == {ORIGINAL, EXTRACTED, INDEX}, "unknown_docx_library")
        _, frozen = selected_bytes(home / ORIGINAL)
        need(digest(frozen) == document.sha, "docx_source_changed")
        parsed = parse_docx(frozen)
        need(digest(parsed.index_text) == document.index_sha
             and len(parsed.paragraphs) == document.paragraph_count, "docx_text_changed")
        _, index, profile, receipt = opened(home / INDEX)
        need(receipt["source_sha256"] == document.index_sha, "docx_index_changed")
        return index, profile, parsed

    @staticmethod
    def _verified_citation(entry, parsed: ParsedDocx, file: DocxDocument) -> DocxCitation:
        line = entry["line_start"]
        exact = parsed.index_lines
        need(type(line) is int and 1 <= line <= len(exact) and entry["line_end"] == line
             and entry["file"] == NODE_NAME and entry["source_sha256"] == file.index_sha
             and entry["excerpt"] == exact[line - 1]
             and entry["excerpt_sha256"] == digest(entry["excerpt"]), "docx_citation_not_in_snapshot")
        mapped = parsed.line_to_paragraph[line - 1]
        return DocxCitation(line, entry["excerpt"], entry["excerpt_sha256"],
                            mapped.number, mapped.anchor, mapped.section)

    @staticmethod
    def _failure(result: Lookup, *, docx: bool) -> SearchView:
        if result.state == "invalid_request":
            return SearchView("invalid_query", "请输入非空的检索词，最多 500 字符、64 个不同词。")
        if result.state == "no_citable_excerpt":
            body = "本轮没找到可引用的正文段落。" if docx else "本轮没找到可引用的原文。"
            scope = "表格、图片等未读取。" if docx else "这不代表资料里没有答案。"
            note = result.note + " " if result.note else ""
            return SearchView("no_citable_excerpt", body + note + "可以试试资料里的原词；" + scope)
        return SearchView("execution_failed", "检索失败：没能核对本机索引或原文，请尝试重新导入。")

    @staticmethod
    def _summary(result: Lookup, count: int, *, docx: bool) -> str:
        if result.weak:
            title = "找到一处匹配字词较少的线索，请核对原文。这不是答案。"
        elif docx:
            title = f"找到 {count} 个可定位的正文段落（不是模型回答）。"
        else:
            title = f"找到 {count} 条可定位的原文（不是模型回答）。"
        return title + (" " + result.note if result.note else "")

    def bound_model_context(self,document):
        if isinstance(document,PdfDocument):
            _,_,lines=self._bound_pdf(document)
            return pdf_model_context(lines,document.pages)
        if isinstance(document,DocxDocument):
            _,_,parsed=self._bound_docx(document)
            return docx_model_context(parsed)
        _,_,lines=self._bound_snapshot(document)
        return markdown_model_context(lines)

    def _lookup_markdown(self, document: Document, query: str, *, require_same_ids=False,
                         evidence_filter=None,inherit_model=False) -> SearchView:
        index, profile, lines = self._bound_snapshot(document)
        model=markdown_model_context(lines) if inherit_model and len(identifier_codes(query))==1 else None
        result = read_with_fallback(index, profile, query, section_for_line=markdown_sections(lines),
                                    require_same_ids=require_same_ids,evidence_filter=evidence_filter,model_context=model,
                                    english_bridge_lines=lines if inherit_model else None)
        if result.state != "excerpts_available":
            return self._failure(result, docx=False)
        refs = []
        reasons = []
        for selected in result.matches:
            entry = selected.entry
            line = entry["line_start"]
            need(entry["file"] == NODE_NAME and type(line) is int and 1 <= line <= len(lines)
                 and line == entry["line_end"] and entry["source_sha256"] == document.sha
                 and entry["excerpt"] == lines[line - 1]
                 and entry["excerpt_sha256"] == digest(entry["excerpt"]), "md_excerpt_does_not_match_snapshot")
            refs.append(Citation(line, entry["excerpt"], entry["excerpt_sha256"]))
            reasons.append(selected.reason)
        need(bool(refs), "no_verified_markdown_sources")
        return SearchView("excerpts_available", self._summary(result, len(refs), docx=False),
                          MatchedTurn(document, query, uuid4().hex, tuple(refs), tuple(reasons)))

    def search(self, document: Document | None, query: str | None, *, require_same_ids=False,
               evidence_filter=None,inherit_model=False) -> SearchView:
        if document is None:
            return super().search(document, query)
        q = query or ""
        try:
            if isinstance(document, PdfDocument):
                return self._lookup_pdf(document,q,require_same_ids=require_same_ids,evidence_filter=evidence_filter,inherit_model=inherit_model)
            if not isinstance(document, DocxDocument):
                return self._lookup_markdown(document,q,require_same_ids=require_same_ids,evidence_filter=evidence_filter,inherit_model=inherit_model)
            index, profile, parsed = self._bound_docx(document)

            def section(line: int) -> tuple[str, ...]:
                mapping = parsed.line_to_paragraph
                return mapping[line - 1].section_path if type(line) is int and 1 <= line <= len(mapping) else ()

            model=docx_model_context(parsed) if inherit_model and len(identifier_codes(q))==1 else None
            result = read_with_fallback(index, profile, q, section_for_line=section,
                                        require_same_ids=require_same_ids,evidence_filter=evidence_filter,model_context=model,
                                        english_bridge_lines=parsed.index_lines if inherit_model else None)
            if result.state != "excerpts_available":
                return self._failure(result, docx=True)
            # Several mapped lines can belong to one paragraph. Keep its best
            # quote together with the reason that actually selected that quote.
            distinct: dict[int, tuple[DocxCitation, MatchReason]] = {}
            for selected in result.matches:
                ref = self._verified_citation(selected.entry, parsed, document)
                distinct.setdefault(ref.paragraph, (ref, selected.reason))
            need(bool(distinct), "no_verified_docx_paragraphs")
            refs, reasons = zip(*distinct.values())
            return SearchView("excerpts_available", self._summary(result, len(refs), docx=True),
                              DocxTurn(document, q, uuid4().hex, refs, reasons))
        except ERRORS:
            return SearchView("execution_failed", "检索失败：未能核对本机索引或原文，请尝试重新导入。")

    def source(self, document: Document | None, turn: Turn | None, query: str | None,
               key: str | None) -> SourceView:
        if isinstance(document, PdfDocument):
            return self._source_pdf(document, turn, query, key)
        if not isinstance(document, DocxDocument):
            return super().source(document, turn, query, key)
        if (not isinstance(turn, DocxTurn) or turn.document != document
                or turn.query != query or not isinstance(key, str)):
            return SourceView("stale_selection", "这条引用已失效，请从本轮结果重新选择。")
        ref = next((ref for i, ref in enumerate(turn.citations) if turn.choice(i) == key), None)
        if ref is None:
            return SourceView("stale_selection", "这条引用已失效，请从本轮结果重新选择。")
        try:
            _, _, parsed = self._bound_docx(document)
            lines = parsed.index_lines
            need(type(ref.line) is int and 1 <= ref.line <= len(lines), "docx_anchor_out_of_range")
            paragraph = parsed.line_to_paragraph[ref.line - 1]
            need(paragraph.number == ref.paragraph and paragraph.anchor == ref.anchor
                 and paragraph.section == ref.section and lines[ref.line - 1] == ref.excerpt
                 and digest(ref.excerpt) == ref.sha, "docx_anchor_mismatch")
        except ERRORS:
            return SourceView("execution_failed", "原文核对失败，未显示这条引用；请重新导入。")
        section = f" · {paragraph.section}" if paragraph.section and paragraph.kind != "heading" else ""
        return SourceView("located", f"{document.name} · {paragraph.anchor}{section}", paragraph.text)

