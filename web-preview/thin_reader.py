"""Local-only adaptor for the independent Wenju Lite browser preview.

Gradio is deliberately not imported here. The actual import and retrieval
pipeline is Lite's, not a simulated response.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3
from uuid import uuid4

from ask import reading_packet
from local_manual import NODE_NAME, fixed_windows_path, import_file, opened, read_markdown
from wenju import Rejected, digest, need

ERRORS = (Rejected, OSError, UnicodeError, sqlite3.Error, KeyError, TypeError, ValueError)


@dataclass(frozen=True)
class Document:
    library: Path
    name: str
    sha: str


@dataclass(frozen=True)
class Citation:
    line: int
    excerpt: str
    sha: str


@dataclass(frozen=True)
class Turn:
    document: Document
    query: str
    nonce: str
    citations: tuple[Citation, ...]

    def choice(self, offset: int) -> str:
        return f"{self.nonce}:{offset}"


@dataclass(frozen=True)
class ImportView:
    state: str
    message: str
    document: Document | None = None


@dataclass(frozen=True)
class SearchView:
    state: str
    message: str
    turn: Turn | None = None


@dataclass(frozen=True)
class SourceView:
    state: str
    label: str
    body: str = ""


def candidate_root(path: Path) -> Path:
    checked = fixed_windows_path(path)
    need(checked.is_dir(), "expected_owned_directory")
    return checked


class LocalReader:
    def __init__(self, upload_root: Path, library_root: Path):
        self.upload_root = candidate_root(upload_root)
        self.library_root = candidate_root(library_root)
        need(not (self.upload_root.is_relative_to(self.library_root)
                  or self.library_root.is_relative_to(self.upload_root)), "storage_roots_must_be_disjoint")

    def select(self, staged_file: str | None) -> ImportView:
        if not staged_file:
            return ImportView("no_document", "未导入资料。请选择本机 UTF-8 Markdown。")
        try:
            # Validate containment before even calling fixed_windows_path, because
            # that function probes filesystem ancestors. Refuse caller paths.
            selected = Path(staged_file)
            need(selected.is_absolute() and ".." not in selected.parts
                 and selected.is_relative_to(self.upload_root), "upload_outside_its_cache")
            source = fixed_windows_path(selected)
            need(source.suffix.casefold() == ".md", "unsupported_file_type")
            library = self.library_root / uuid4().hex
            receipt = import_file(source, library)
            current = Document(library, receipt["source_display_name"], receipt["source_sha256"])
        except ERRORS:
            return ImportView("import_failed", "导入失败：请选择不超过 1 MB、含中文、英文或数字的 UTF-8 Markdown。本页已清空上一次结果。")
        return ImportView("ready", f"已导入：{current.name}（内容指纹 {current.sha[:12]}）", current)

    def _bound_snapshot(self, document: Document):
        need(isinstance(document, Document) and document.library.parent == self.library_root,
             "unknown_library")
        home, index, profile, receipt = opened(document.library)
        need(receipt["original_file_name"] == document.name
             and receipt["source_sha256"] == document.sha, "document_changed")
        _, raw = read_markdown(home / "source" / NODE_NAME)
        need(digest(raw) == document.sha, "source_bytes_changed")
        # Exactly the same physical-line convention as Lite's indexer.
        return index, profile, raw.decode("utf-8").splitlines()

    def search(self, document: Document | None, query: str | None) -> SearchView:
        if document is None:
            return SearchView("no_document", "请先导入资料。")
        try:
            index, profile, lines = self._bound_snapshot(document)
            packet = reading_packet(index, query or "", profile)
            if packet["state"] == "invalid_request":
                return SearchView("invalid_query", "请输入非空的检索词，最多 500 字符、64 个不同词。")
            if packet["state"] == "no_citable_excerpt":
                details = "试试资料里的中文或英文原词。"
                return SearchView("no_citable_excerpt", f"未找到可引用的原文。{details}这不代表资料没有答案。")
            need(packet["state"] == "excerpts_available"
                 and packet["generated_answer"] is False and packet["model_requests"] == 0,
                 "retrieval_did_not_finish")
            citations = []
            for entry in packet["citations"]:
                line = entry["line_start"]
                need(entry["file"] == NODE_NAME and type(line) is int
                     and 1 <= line <= len(lines) and line == entry["line_end"]
                     and entry["source_sha256"] == document.sha and entry["excerpt"] == lines[line - 1]
                     and entry["excerpt_sha256"] == digest(entry["excerpt"]), "excerpt_does_not_match_snapshot")
                citations.append(Citation(line, entry["excerpt"], entry["excerpt_sha256"]))
            need(bool(citations), "no_citations_to_display")
        except ERRORS:
            return SearchView("execution_failed", "检索失败：没有完成检索或原文核对，未显示上一次的引用。")
        return SearchView("excerpts_available",
                          (f"找到 {len(citations)} 条可定位原文（不是模型回答）。" if not packet["weak_literal_match"]
                           else "找到一条弱匹配的原文线索，请核对上下文；这不是答案。"),
                          Turn(document, query or "", uuid4().hex, tuple(citations)))

    def source(self, document: Document | None, turn: Turn | None, query: str | None,
               key: str | None) -> SourceView:
        if (document is None or turn is None or turn.document != document
                or turn.query != query or not isinstance(key, str)):
            return SourceView("stale_selection", "这条引用已失效。请从本轮结果重新选择。")
        selected = next((item for i, item in enumerate(turn.citations) if turn.choice(i) == key), None)
        if selected is None:
            return SourceView("stale_selection", "这条引用已失效。请从本轮结果重新选择。")
        try:
            _, _, lines = self._bound_snapshot(document)
            n = selected.line
            need(1 <= n <= len(lines) and lines[n - 1] == selected.excerpt
                 and digest(lines[n - 1]) == selected.sha, "selected_excerpt_does_not_match_snapshot")
            lo, hi = max(1, n - 2), min(len(lines), n + 2)
            body = "\n".join(f'{"▶" if i == n else " "} {i:>5} │ {lines[i - 1]}'
                             for i in range(lo, hi + 1))
        except ERRORS:
            return SourceView("execution_failed", "原文核对失败；该引用未显示，请重新导入资料。")
        return SourceView("located", f"{document.name} · 第 {n} 行（▶ 标记）", body)
