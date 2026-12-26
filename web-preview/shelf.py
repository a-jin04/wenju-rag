"""Search explicitly scoped local shelf items and verify exact per-file citations."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from docx_reader import citation_anchor, citation_reason
from docx_text import DocxError
from local_manual import fixed_windows_path
from offline_docx import stage_selected
from pdf_reader import PdfCitation, PdfDocument
from pdf_text import PdfError
from shelf_features import (FeatureQuestion, feature_note, original_mentions_features, requested_features,
                            split_feature_question)
from shelf_steps import Card, SectionOption, read_procedure
from shelf_store import ALL, MAX_ITEMS, RUNS, Change, Item, ShelfStore, _item, is_id
from term_lookup import identifier_codes
from thin_reader import ERRORS, SourceView, Turn
from wenju import need, query_tokens

ALL_PRESENTED = re.compile(r"all:([0-9a-f]{32}):(\d{1,19})\Z", re.ASCII)


def collection_scope(version: tuple[str, int]) -> str:
    """A UI's explicit 'all' refers to the membership it actually showed."""
    return f"all:{version[0]}:{version[1]}"


def _scope_request(scope):
    if scope == ALL:
        return "all", None  # a freshly issued CLI/API request for everything now
    if is_id(scope):
        return "single", None
    if isinstance(scope, str) and (suffix := ALL_PRESENTED.fullmatch(scope)):
        return "all", (suffix[1], int(suffix[2]))
    return None, None


@dataclass(frozen=True)
class FileResult:
    item: Item
    state: str
    message: str
    count: int


@dataclass(frozen=True)
class ShelfHit:
    item: Item
    turn: Turn
    offset: int
    feature: str | None = None
    step: int | None = None

    @property
    def citation(self):
        return self.turn.citations[self.offset]

    @property
    def label(self) -> str:
        anchor = f"{self.item.label} · {citation_anchor(self.citation)}"
        if self.step is not None:
            return f"第 {self.step} 步 · {anchor}"
        return f"「{self.feature}」 · {anchor}" if self.feature else anchor


@dataclass(frozen=True)
class ShelfTurn:
    identity: str
    revision: int
    scope: str
    query: str
    nonce: str
    hits: tuple[ShelfHit, ...]
    card: Card | None = None

    def choice(self, offset: int) -> str:
        return self.nonce + ":" + str(offset)


@dataclass(frozen=True)
class FeatureResult:
    label: str
    state: str
    count: int
    message: str


@dataclass(frozen=True)
class ShelfSection:
    item: Item
    section: SectionOption

    @property
    def label(self):
        return f"{self.section.title} · {self.item.label} · {citation_anchor(self.section.citation)}"

    def packet(self):
        ref=self.section.citation
        out={"choice":self.section.token,"title":self.section.title,"item":self.item.packet(),
             "anchor":citation_anchor(ref),"original_heading":ref.excerpt,"relation":self.section.relation}
        if isinstance(ref,PdfCitation):
            out["physical_page"]=ref.physical_page
        return out


@dataclass(frozen=True)
class ShelfSearch:
    state: str
    message: str
    files: tuple[FileResult, ...] = ()
    turn: ShelfTurn | None = None
    required_features: tuple[str, ...] = ()
    feature_results: tuple[FeatureResult, ...] = ()
    card: Card | None = None
    procedure_reason: str | None = None
    sections: tuple[ShelfSection, ...] = ()


def add_file(store: ShelfStore, user_file: Path, note: str | None = None) -> Change:
    """Stage only the explicitly named input, never search folders for other files."""
    try:
        source = user_file.absolute()
        need(not source.is_relative_to(store.home), "do_not_import_an_internal_shelf_snapshot")
        with TemporaryDirectory(dir=fixed_windows_path(RUNS), prefix="shelf-select-") as temp:
            uploads = fixed_windows_path(Path(temp) / "selected", last_may_be_missing=True)
            uploads.mkdir()
            from docx_reader import MixedReader
            staged = stage_selected(MixedReader(uploads, store.items), source)
            return store.add(str(staged), uploads, note)
    except (DocxError, PdfError) as exc:
        return Change("not_added", f"导入失败：{exc}")
    except ERRORS:
        return Change("not_added", "无法读取所选本机文件。资料没有被修改。")


def replace_file(store: ShelfStore, old_id: str, user_file: Path, note: str | None = None) -> Change:
    """CLI replacement stages only the chosen new file, against one observed old ID."""
    try:
        selection = store.prepare_replacement(old_id)
        if selection is None:
            return Change("not_replaced", "请使用当前资料夹中一份旧资料的完整 ID。")
        path = user_file.absolute()
        need(not path.is_relative_to(store.home), "do_not_replace_from_an_internal_shelf_snapshot")
        with TemporaryDirectory(dir=fixed_windows_path(RUNS), prefix="shelf-replace-select-",
                                ignore_cleanup_errors=True) as temp:
            uploads = fixed_windows_path(Path(temp) / "selected", last_may_be_missing=True)
            uploads.mkdir()
            from docx_reader import MixedReader
            staged = stage_selected(MixedReader(uploads, store.items), path)
            return store.replace(selection, str(staged), uploads, note)
    except (DocxError, PdfError) as exc:
        return Change("not_replaced", f"新版导入失败：{exc} 没有替换旧索引。")
    except ERRORS:
        return Change("not_replaced", "无法读取所选新文件，或资料夹不可用；没修改原文件。")


class Shelf:
    def __init__(self, store: ShelfStore):
        self.store = store

    def search(self, scope: str | None, query: str | None) -> ShelfSearch:
        mode, visible_version = _scope_request(scope)
        if mode is None:
            return ShelfSearch("invalid_scope", "请明确选择一份资料，或选择「全部资料」；不会自动扩大范围。")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500 or len(set(query_tokens(query))) > 64:
            return ShelfSearch("invalid_query", "请输入检索词，最多 500 字符、64 个不同词。")
        strict_codes = identifier_codes(query)
        parts = split_feature_question(query)
        if parts and len(strict_codes) <= 1:
            if mode != "single":
                return ShelfSearch("invalid_scope", "请先选一份资料，再分别核对这两项功能；不会把不同说明书拼在一起。")
            return self._search_two_features(scope, query, parts)
        features = requested_features(query)
        accept = (lambda line: original_mentions_features(line, features)) if features else None
        if not strict_codes:
            code_note=""
        elif mode=="single" and len(strict_codes)==1:
            code_note=" 型号从原句或所选资料明确的标题核对，不用相近型号代替。"
        else:
            code_note=" 明确的编号需在原句中核对，不用相近编号代替。"
        topic_note = feature_note(features)
        try:
            with self.store.tx() as db:
                identity, rev = self.store.version(db)
                if visible_version is not None and visible_version != (identity, rev):
                    return ShelfSearch("invalid_scope", "资料夹在别处改过。请刷新并重新选择范围；没有自动扩大本次检索。")
                if mode == "all":
                    rows = self.store.rows(db)
                    if not rows:
                        return ShelfSearch("no_document", "资料夹还没有资料，请先加入一份。")
                else:
                    row = self.store.row(db, scope)
                    if row is None:
                        return ShelfSearch("invalid_scope", "这份资料不在当前资料夹，不会自动搜其他资料。")
                    rows = [row]
                need(len(rows) <= MAX_ITEMS, "shelf_document_count_outside_bounds")
                engine = self.store.reader()
                hits, per_file = [], []
                failed, matched_files = 0, 0
                for row in rows:
                    item = _item(row)
                    try:
                        document = self.store.document(row)
                        found = engine.search(document,query,require_same_ids=True,evidence_filter=accept,inherit_model=mode=="single")
                        if found.turn is not None:
                            actual = found.turn
                            need(found.state == "excerpts_available" and actual.document == document
                                 and actual.query == query and bool(actual.citations), "inconsistent_shelf_reader")
                            hits.extend(ShelfHit(item, actual, index) for index in range(len(actual.citations)))
                            per_file.append(FileResult(item, found.state, found.message, len(actual.citations)))
                            matched_files += 1
                        elif found.state == "no_citable_excerpt":
                            per_file.append(FileResult(item, found.state, found.message, 0))
                        else:
                            failed += 1
                            per_file.append(FileResult(item, found.state, found.message, 0))
                    except ERRORS:
                        failed += 1
                        per_file.append(FileResult(item, "execution_failed",
                                                   "没能核对这份资料的索引或快照；请移除后重新加入。", 0))
        except ERRORS:
            return ShelfSearch("execution_failed", "没能完成本机资料夹检索，未显示过去的引用。")
        summary = ("全部" if mode == "all" else "仅所选") + f" {len(rows)} 份资料。"
        if failed:
            summary += f" 有 {failed} 份没有完成核对，不能把它们当作没找到。"
        if not hits:
            state = "execution_failed" if failed else "no_citable_excerpt"
            return ShelfSearch(state, f"{summary} 本轮没有可显示的原文；不代表资料里没有。{code_note}{topic_note}",
                               tuple(per_file), required_features=features)
        state = "partial_results" if failed else "excerpts_available"
        text = (f"{summary} 从 {matched_files} 份资料找到 {len(hits)} 条原文，"
                "按文件分别显示，不是模型回答。" + code_note + topic_note)
        context = ShelfTurn(identity, rev, scope, query, uuid4().hex, tuple(hits))
        return ShelfSearch(state, text, tuple(per_file), context, features)

    def steps(self, scope: str | None, query: str | None, *, choice: str | None = None) -> ShelfSearch:
        mode, _ = _scope_request(scope)
        if mode != "single":
            return ShelfSearch("invalid_scope", "请先选一份说明书再找步骤；不会从多份资料里拼步骤。",
                               procedure_reason="single_document_required")
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500 or len(set(query_tokens(query))) > 64:
            return ShelfSearch("invalid_query", "请输入操作名称或一个具体的操作问题。",
                               procedure_reason="invalid_query")
        try:
            with self.store.tx() as db:
                identity, revision = self.store.version(db)
                row = self.store.row(db, scope)
                if row is None:
                    return ShelfSearch("invalid_scope", "这份资料不在当前资料夹，不会自动搜其他资料。",
                                       procedure_reason="missing_document")
                item = _item(row)
                document = self.store.document(row)
                result = read_procedure(self.store.reader(), document, query, shelf_key=(identity,revision,item.ident),
                                        choice=choice)
                if result.sections:
                    options = tuple(ShelfSection(item, section) for section in result.sections)
                    return ShelfSearch("section_options",result.message,procedure_reason=result.reason,sections=options)
                if result.reason == "section_choice_stale":
                    return ShelfSearch("invalid_section", result.message, procedure_reason=result.reason)
                if result.turn:
                    turn = result.turn
                    need(turn.document == document and turn.query == query and bool(turn.citations),
                         "inconsistent_procedure_scope")
                    if result.card:
                        need(len(turn.citations) == result.card.count, "wrong_number_of_procedure_sources")
                        basis = ("按 Word 自动编号摘录，" if result.card.numbering == "docx_auto"
                                 else "按原文编号摘录，")
                        message = (f"步骤卡：{result.card.title}（型号 {result.card.model}，共 {result.card.count} 步）。"
                                   f"{basis}点每一步可核对出处。")
                    else:
                        chosen_note = f"所选小节「{result.selected_title}」。" if result.selected_title else ""
                        message = (f"{chosen_note}没有组成步骤卡：{result.message} "
                                   "以下是所选资料中可核对的原文片段，不是完整操作步骤。")
                    hits = tuple(ShelfHit(item, turn, i, step=(i + 1 if result.card else None))
                                 for i in range(len(turn.citations)))
                    outer = ShelfTurn(identity, revision, scope, query, uuid4().hex, hits, result.card)
                    detail = FileResult(item, "excerpts_available", message, len(hits))
                    return ShelfSearch("excerpts_available", message, (detail,), outer,
                                       card=result.card, procedure_reason=result.reason)
        except ERRORS:
            return ShelfSearch("execution_failed", "未能完成步骤的本机原文与索引核对；没有显示旧步骤卡。",
                               procedure_reason="verification_failed")
        if choice is not None:
            return ShelfSearch("no_citable_excerpt",f"没有组成步骤卡：{result.message}",
                               procedure_reason=result.reason)
        # Strictly the same selected file and the user's original query.
        # Ordinary retrieval is only a fallback for reading, never step input.
        fallback = self.search(scope, query)
        if fallback.turn is not None and (fallback.turn.identity, fallback.turn.revision) != (identity, revision):
            return ShelfSearch("invalid_scope", "资料夹在核对中改过。请重新选择再查，没有显示过期原文。",
                               procedure_reason="scope_changed")
        return replace(fallback, message=f"没有组成步骤卡：{result.message} 原文检索：{fallback.message}",
                       procedure_reason=result.reason)

    def _search_two_features(self, scope: str, query: str, parts: tuple[FeatureQuestion, ...]) -> ShelfSearch:
        try:
            # Keep one read snapshot of the chosen file. Both subqueries keep
            # the subject/model and apply the ordinary exact-source checks.
            with self.store.tx() as db:
                identity, revision = self.store.version(db)
                row = self.store.row(db, scope)
                if row is None:
                    return ShelfSearch("invalid_scope", "这份资料不在当前资料夹，不会自动搜其他资料。")
                chosen = _item(row)
                proofs, details, file_notes = [], [], []
                for part in parts:
                    sub = self.search(scope, part.query)
                    count = 0
                    if sub.turn is not None:
                        actual = sub.turn
                        need(actual.identity == identity and actual.revision == revision
                             and actual.scope == scope and actual.query == part.query,
                             "split_query_scope_changed")
                        for found in actual.hits:
                            need(found.item == chosen, "split_query_crossed_the_chosen_file")
                            proofs.append(ShelfHit(chosen, found.turn, found.offset, part.label))
                            count += 1
                    if sub.state == "excerpts_available" and count:
                        state = "excerpts_available"
                        concise = f"找到 {count} 条原文"
                    elif sub.state == "no_citable_excerpt":
                        state = "no_citable_excerpt"
                        concise = "没找到可引用的原文"
                    else:
                        state = "execution_failed"
                        concise = "没能完成原文核对，不能当作没有"
                    details.append(FeatureResult(part.label, state, count, concise))
                    file_notes.append(f"{part.label}：{sub.files[0].message if sub.files else sub.message}")
        except ERRORS:
            return ShelfSearch("execution_failed", "两项功能没有完成核对，未展示旧的引用。")
        failures = sum(d.state == "execution_failed" for d in details)
        if proofs:
            state = "partial_results" if failures else "excerpts_available"
            turn = ShelfTurn(identity, revision, scope, query, uuid4().hex, tuple(proofs))
        else:
            state = "execution_failed" if failures else "no_citable_excerpt"
            turn = None
        statements = "；".join(f"{d.label}：{d.message}" for d in details)
        summary = "仅在所选资料分开查两项。 " + statements + "。没找到，不等于不支持。"
        data = (FileResult(chosen,state," ".join(file_notes),len(proofs)),)
        return ShelfSearch(state,summary,data,turn,tuple(p.label for p in parts),tuple(details))

    def source(self, scope: str | None, query: str | None, turn: ShelfTurn | None, key: str | None) -> SourceView:
        stale = SourceView("stale_selection", "这条出处已失效。请在当前范围重新检索。")
        mode, _ = _scope_request(scope)
        if (not isinstance(turn, ShelfTurn) or scope != turn.scope or query != turn.query
                or not isinstance(key, str) or mode is None):
            return stale
        hit = next((hit for i, hit in enumerate(turn.hits) if turn.choice(i) == key), None)
        if hit is None or (mode == "single" and scope != hit.item.ident):
            return stale
        try:
            with self.store.tx() as db:
                if self.store.version(db) != (turn.identity, turn.revision):
                    return stale
                row = self.store.row(db, hit.item.ident)
                if row is None or _item(row) != hit.item:
                    return stale
                doc = self.store.document(row)
                inner = hit.turn.query
                if hit.feature is not None:
                    part_queries = {part.label:part.query for part in split_feature_question(query)}
                    if mode != "single" or part_queries.get(hit.feature) != inner:
                        return stale
                elif inner != query:
                    return stale
                checked = self.store.reader().source(doc, hit.turn, inner, hit.turn.choice(hit.offset))
                if checked.state != "located":
                    return checked
        except ERRORS:
            return SourceView("execution_failed", "未能重新核对这条原文，没有展示旧内容。")
        return SourceView("located", hit.label, checked.body)

    def packet(self, scope: str | None, query: str | None, *, steps: bool = False,
               section: str | None = None) -> dict:
        result = self.steps(scope, query, choice=section) if steps else self.search(scope, query)
        out = {"state": result.state, "message": result.message, "scope": scope,
               "files": [{"item": f.item.packet(), "state": f.state, "message": f.message,
                          "citation_count": f.count} for f in result.files],
               "citations": [], "required_features": list(result.required_features),
               "model_requests": 0, "sent_externally": False}
        if result.procedure_reason is not None:
            out["procedure_reason"] = result.procedure_reason
        if result.sections:
            out["section_options"] = [option.packet() for option in result.sections]
        if result.feature_results:
            out["feature_results"] = [dict(feature=p.label, state=p.state, citation_count=p.count,
                                           message=p.message) for p in result.feature_results]
        if result.turn is None:
            return out
        for i, hit in enumerate(result.turn.hits):
            exact = self.source(scope, query, result.turn, result.turn.choice(i))
            if exact.state != "located":
                if steps:
                    out["procedure_reason"] = "verification_failed"
                return {**out, "state": "execution_failed", "message": exact.label, "citations": []}
            citation = hit.citation
            listed = {"item": hit.item.packet(), "label": exact.label, "anchor": citation_anchor(citation),
                      "excerpt": citation.excerpt, "context": exact.body,
                      "match": citation_reason(hit.turn, hit.offset).packet()}
            if hit.feature is not None:
                listed["feature"] = hit.feature
            if hit.step is not None:
                listed["step"] = hit.step
            if isinstance(citation, PdfCitation):
                listed["physical_page"] = citation.physical_page
            out["citations"].append(listed)
        if result.card is not None:
            out["step_card"] = result.card.packet()
        return out
