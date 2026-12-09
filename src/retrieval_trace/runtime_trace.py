"""Read-only retrieval-stage observation for the fixed Kotaemon image.

Enabled with ``RAG_RETRIEVAL_TRACE=1`` (loaded from
``src/runtime_guard/sitecustomize.py``).  The module wraps a small number of
existing call sites to record what the real pipeline already computed:

- ``VectorRetrieval.run`` / ``_filter_docs``: retrieval duration, candidate
  snapshot before the final top-k filter, and the actual returned documents.
- ``DashScopeReranking.run``: pre-rerank snapshot, rerank order/scores, and
  rerank duration (a subset of the retrieval duration).
- ``FullQAPipeline.retrieve``: the real final list passed to the evidence
  pipeline.
- ``PrepareEvidencePipeline.run``: only the length of the evidence text that is
  actually prepared for the LLM (not its content).
- ``FullQAPipeline.stream``: a request-scoped ContextVar, and a final collapsed
  info-panel block.

No provider request is added.  No business return value, ordering, score,
metadata, prompt, or candidate count is changed.  Snapshots copy scalar fields;
Document objects are never retained after the call that produced them.
"""
from __future__ import annotations

import hashlib
import html
import inspect
import json
import os
import re
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

EXPECTED_SOURCE_SHA256 = {
    "kotaemon.indices.vectorindex": (
        "875c35287e356995e50fb4890c6730df055b8381b0b3583affc8809bf7abef3a"
    ),
    "ktem.reasoning.simple": (
        "c1a6275ed3d4bcde49330024236756490ec31788fc3e7ebd3e20469985e0afe7"
    ),
    "kotaemon.indices.qa.format_context": (
        "ad4827c0e56143ca8fa0fb42b3aae00f22055bede28c34efec89e8e3a774456c"
    ),
    "kotaemon.indices.qa.citation_qa": (
        "bc072eb828470f9e69ee1fa6a6a129790e75e67811776455fa0a98a9a99693de"
    ),
    "kotaemon.indices.qa.citation_qa_inline": (
        "c22eda1fee8c4bcf4ccc198f6451b82f1fec554fc55164fde53c3c2c0925e174"
    ),
}

_current_trace: ContextVar[Optional["TraceState"]] = ContextVar(
    "rag_current_trace", default=None
)
_current_call: ContextVar[Optional["RetrievalCall"]] = ContextVar(
    "rag_current_retrieval_call", default=None
)
_activated = False
_install_wrapped = False


def _env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default) == "1"


def _write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


def _install_log(payload: dict) -> None:
    path = Path(
        os.environ.get(
            "RAG_RETRIEVAL_TRACE_LOG", "/probe/runtime/retrieval_trace_install.json"
        )
    )
    _write_json(path, payload)


def _short(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _fmt_ms(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:.0f} ms"


def _fmt_score(value: Optional[float], mode: str = "") -> str:
    if mode == "text" and value is not None and abs(value + 1.0) < 1e-9:
        return "未提供有效分数"
    if value is None:
        return "—"
    return f"{value:.4f}"


def _doc_id(doc: Any) -> str:
    value = getattr(doc, "doc_id", None) or getattr(doc, "id_", None) or ""
    return str(value)


def _doc_text(doc: Any) -> str:
    return str(getattr(doc, "text", "") or getattr(doc, "content", "") or "")


def _doc_meta(doc: Any) -> dict:
    return getattr(doc, "metadata", {}) or {}


def _source_label(meta: dict) -> str:
    source = meta.get("file_name") or meta.get("source") or "-"
    page = meta.get("page_label")
    if page:
        return f"{source} (p.{page})"
    return str(source)


@dataclass
class Candidate:
    order: int
    occurrence: int
    doc_id: str
    source: str
    original_score: Optional[float]
    preview: str
    doc_type: str
    rerank_rank: Optional[int] = None
    rerank_score: Optional[float] = None
    rerank_missing: bool = False
    final_rank: Optional[int] = None
    final_ambiguous: bool = False


@dataclass
class FinalDoc:
    rank: int
    occurrence: int
    doc_id: str
    source: str
    # Candidate identity (1-based order) when the final Document object can be
    # matched to the pre-rerank snapshot. None means identity was not reliable.
    candidate_order: Optional[int] = None
    ambiguous: bool = False


@dataclass
class RetrievalCall:
    mode: str
    started: float = field(default_factory=time.perf_counter)
    retrieval_ms: Optional[float] = None
    candidates: list[Candidate] = field(default_factory=list)
    rerank_enabled: bool = False
    rerank_ms: Optional[float] = None
    rerank_error: Optional[str] = None
    rerank_returned: Optional[int] = None
    final_docs: list[FinalDoc] = field(default_factory=list)
    error: Optional[str] = None
    _obj_to_candidate: dict[int, Candidate] = field(default_factory=dict)

    def capture_candidates(self, documents: list[Any]) -> None:
        if self.candidates:
            return
        occurrences: dict[str, int] = {}
        for order, doc in enumerate(documents, start=1):
            doc_id = _doc_id(doc)
            occurrence = occurrences.get(doc_id, 0)
            occurrences[doc_id] = occurrence + 1
            meta = _doc_meta(doc)
            score = getattr(doc, "score", None)
            try:
                score = None if score is None else float(score)
            except (TypeError, ValueError):
                score = None
            candidate = Candidate(
                order=order,
                occurrence=occurrence,
                doc_id=doc_id,
                source=_source_label(meta),
                original_score=score,
                preview=_short(_doc_text(doc), 90),
                doc_type=str(meta.get("type", "") or ""),
            )
            self.candidates.append(candidate)
            try:
                self._obj_to_candidate[id(doc)] = candidate
            except Exception:
                pass

    def finish_rerank(
        self,
        ordered: list[Any],
        elapsed_ms: float,
        error: Optional[str] = None,
    ) -> None:
        self.rerank_enabled = True
        self.rerank_ms = elapsed_ms
        self.rerank_error = error
        self.rerank_returned = len(ordered) if not error else 0
        seen: set[int] = set()
        fallback_occurrence: dict[str, int] = {}
        by_key: dict[tuple[str, int], Candidate] = {
            (c.doc_id, c.occurrence): c for c in self.candidates
        }
        for rank, doc in enumerate(ordered, start=1):
            candidate = self._obj_to_candidate.get(id(doc))
            if candidate is not None and candidate.doc_id != _doc_id(doc):
                # Guard against id() reuse; identity is only a hint.
                candidate = None
            if candidate is None:
                doc_id = _doc_id(doc)
                occurrence = fallback_occurrence.get(doc_id, 0)
                fallback_occurrence[doc_id] = occurrence + 1
                candidate = by_key.get((doc_id, occurrence))
            if candidate is None or id(candidate) in seen:
                continue
            seen.add(id(candidate))
            candidate.rerank_rank = rank
            score = _doc_meta(doc).get("reranking_score")
            try:
                candidate.rerank_score = (
                    None if score is None else float(score)
                )
            except (TypeError, ValueError):
                candidate.rerank_score = None
        for candidate in self.candidates:
            if candidate.rerank_rank is None:
                candidate.rerank_missing = True
        # Keep _obj_to_candidate until capture_final so duplicate IDs can be
        # matched by object identity rather than re-numbered occurrences.

    def capture_final(self, documents: list[Any]) -> None:
        """Capture the pipeline's real final list.

        Match by the original Document object first. Same-ID candidates are
        never re-numbered against the final subset: if identity is unavailable
        and more than one candidate shares the ID, the mapping is marked
        ambiguous instead of guessing.
        """
        final: list[FinalDoc] = []
        used: set[int] = set()
        final_occurrences: dict[str, int] = {}
        for rank, doc in enumerate(documents, start=1):
            doc_id = _doc_id(doc)
            occurrence = final_occurrences.get(doc_id, 0)
            final_occurrences[doc_id] = occurrence + 1

            candidate = self._obj_to_candidate.get(id(doc))
            if candidate is not None and (
                candidate.doc_id != doc_id or id(candidate) in used
            ):
                # Guard against id() reuse and already-claimed snapshots.
                candidate = None
            if candidate is None:
                matches = [
                    c
                    for c in self.candidates
                    if c.doc_id == doc_id and id(c) not in used
                ]
                if len(matches) == 1:
                    candidate = matches[0]
            if candidate is not None:
                used.add(id(candidate))
                final.append(
                    FinalDoc(
                        rank=rank,
                        occurrence=occurrence,
                        doc_id=doc_id,
                        source=_source_label(_doc_meta(doc)),
                        candidate_order=candidate.order,
                    )
                )
            else:
                same_id = [c for c in self.candidates if c.doc_id == doc_id]
                final.append(
                    FinalDoc(
                        rank=rank,
                        occurrence=occurrence,
                        doc_id=doc_id,
                        source=_source_label(_doc_meta(doc)),
                        ambiguous=len(same_id) > 1,
                    )
                )
        self.final_docs = final

    def apply_final_marks(self) -> None:
        """Apply final retention to candidates from the recorded final list.

        Explicit candidate_order wins. An unmatched final doc with a unique
        same-ID candidate can be matched; multiple same-ID candidates are
        marked ambiguous. No mark is inferred by re-numbering the final subset.
        """
        for candidate in self.candidates:
            candidate.final_rank = None
            candidate.final_ambiguous = False

        claimed: set[int] = set()
        for final_doc in self.final_docs:
            if final_doc.candidate_order is None:
                continue
            index = final_doc.candidate_order - 1
            if 0 <= index < len(self.candidates):
                candidate = self.candidates[index]
                if index not in claimed:
                    candidate.final_rank = final_doc.rank
                    claimed.add(index)

        for final_doc in self.final_docs:
            if final_doc.candidate_order is not None:
                continue
            matches = [
                (index, c)
                for index, c in enumerate(self.candidates)
                if c.doc_id == final_doc.doc_id
                and index not in claimed
                and c.final_rank is None
            ]
            if final_doc.ambiguous or len(matches) > 1:
                for index, candidate in matches:
                    candidate.final_ambiguous = True
            elif len(matches) == 1:
                index, candidate = matches[0]
                candidate.final_rank = final_doc.rank
                claimed.add(index)


@dataclass
class TraceState:
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "running"
    error: Optional[str] = None
    calls: list[RetrievalCall] = field(default_factory=list)
    final_docs: list[FinalDoc] = field(default_factory=list)
    final_captured: bool = False
    evidence_chars: Optional[int] = None
    evidence_inputs: Optional[int] = None
    evidence_mode: Optional[str] = None

    def new_call(self, mode: str) -> RetrievalCall:
        call = RetrievalCall(mode=mode or "")
        self.calls.append(call)
        return call

    def primary_call(self) -> Optional[RetrievalCall]:
        for call in self.calls:
            if call.candidates:
                return call
        return self.calls[-1] if self.calls else None


def _apply_final_marks(trace: TraceState, call: RetrievalCall) -> None:
    if trace.final_captured:
        call.final_docs = list(trace.final_docs)
    call.apply_final_marks()


def render_panel(trace: TraceState) -> str:
    """Render the collapsed info-panel block from the request's trace."""
    call = trace.primary_call()
    mode = call.mode if call else ""
    mode_label = {"vector": "vector", "text": "text", "hybrid": "hybrid"}.get(
        mode, mode or "未知"
    )
    candidates = call.candidates if call else []
    if call is not None:
        if trace.final_captured:
            call.final_docs = list(trace.final_docs)
        # Use the same recorded marks for the table and the trace JSON.
        call.apply_final_marks()
    final_docs = call.final_docs if call else []
    unique_ids = len({c.doc_id for c in candidates})
    duplicate_count = max(0, len(candidates) - unique_ids)
    rerank_on = bool(call and call.rerank_enabled)
    rerank_error = call.rerank_error if call else None
    total_ms = (
        sum(c.retrieval_ms or 0.0 for c in trace.calls)
        if any(c.retrieval_ms is not None for c in trace.calls)
        else None
    )
    rerank_ms = (
        sum(c.rerank_ms or 0.0 for c in trace.calls if c.rerank_ms is not None)
        if any(c.rerank_ms is not None for c in trace.calls)
        else None
    )

    summary_parts = [mode_label]
    if candidates:
        summary_parts.append(f"候选 {len(candidates)}")
    summary_parts.append(f"最终 {len(final_docs)}")
    if rerank_on and not rerank_error:
        summary_parts.append("已重排")
    elif rerank_error:
        summary_parts.append("重排失败")
    elif call is not None:
        summary_parts.append("未启用重排")
    summary_parts.append(f"trace {trace.trace_id}")
    summary = html.escape(" · ".join(summary_parts))

    if not trace.calls:
        body = (
            "<p><b>本次未采集到检索过程。</b> "
            "当前推理模式未接入采集，或本次请求未发生检索。</p>"
        )
        return _collapsible(f"本次检索过程 · {summary}", body)

    if call is None:
        body = "<p><b>本次未采集到检索候选。</b></p>"
        return _collapsible(f"本次检索过程 · {summary}", body)

    # 1. Chain
    if candidates:
        chain = f"{html.escape(mode_label)} 召回（实际 {len(candidates)} 条）"
    else:
        chain = f"{html.escape(mode_label)} 检索（未采集到候选）"
    if rerank_on and not rerank_error:
        chain += (
            f" → Qwen3-Rerank（返回 {call.rerank_returned or 0} 条，"
            f"{_fmt_ms(call.rerank_ms)}）"
        )
    elif rerank_error:
        chain += f" → 重排失败（{html.escape(rerank_error)}）"
    else:
        chain += " → 未启用重排"
    chain += f" → 最终返回 {len(final_docs)} 条"
    chain_html = f"<p><b>链路：</b>{chain}</p>"

    # 2. Metrics
    unique_note = f"（唯一片段 {unique_ids}"
    if duplicate_count:
        unique_note += f"，另有 {duplicate_count} 条重复 ID"
    unique_note += "）"
    ambiguous_count = sum(1 for c in candidates if c.final_ambiguous)
    metrics = [
        f"<li>实际策略：{html.escape(mode_label)}</li>",
        f"<li>候选条数：{len(candidates)} {unique_note}</li>",
        f"<li>最终检索返回：{len(final_docs)} 条</li>",
        (
            f"<li>检索总耗时（含重排）：{_fmt_ms(total_ms)}"
            + (
                f"；其中重排 {_fmt_ms(rerank_ms)}（已包含在总耗时内，不另行相加）"
                if rerank_on
                else "；未启用重排"
            )
            + "</li>"
        ),
        (
            "<li>实际生成上下文："
            + (
                f"已采集 answering pipeline 收到的 evidence 文本 "
                f"{trace.evidence_chars:,} 字符（PrepareEvidencePipeline 截断后；"
                f"来自 {trace.evidence_inputs} 条最终检索结果；"
                "prompt 组装是否再截断未逐字核验）"
                if trace.evidence_chars is not None
                else "未采集"
            )
            + "</li>"
        ),
        "<li>答案已引用：本面板未统计，见上方证据面板中的引用标记；"
        "最终检索返回 ≠ 实际生成上下文 ≠ 答案已引用。</li>",
    ]
    if ambiguous_count:
        metrics.append(
            f"<li>保留标记：{ambiguous_count} 条候选与同 ID 最终结果无法可靠对应，"
            "表格标为“无法区分”。</li>"
        )
    if len(trace.calls) > 1:
        metrics.append(
            f"<li>本次共 {len(trace.calls)} 次检索调用；表格展示首个有候选的调用。</li>"
        )
    if call.error:
        metrics.append(
            f"<li style='color:#b91c1c'>检索错误：{html.escape(call.error)}</li>"
        )
    metrics_html = "<ul style='margin:4px 0 8px 18px;padding:0'>" + "".join(
        metrics
    ) + "</ul>"

    # 3. Before/after table
    if candidates:
        order_label = {
            "vector": "向量召回序位",
            "text": "全文候选序位",
            "hybrid": "混合候选序位",
        }.get(mode, "候选序位")
        rows = []
        for candidate in candidates:
            rerank_rank = (
                str(candidate.rerank_rank)
                if candidate.rerank_rank is not None
                else ("未返回" if candidate.rerank_missing else "—")
            )
            if (
                candidate.rerank_rank is not None
                and candidate.rerank_rank != candidate.order
            ):
                delta = candidate.order - candidate.rerank_rank
                change = f"↑{delta}" if delta > 0 else f"↓{-delta}"
            elif candidate.rerank_rank is not None:
                change = "0"
            else:
                change = "—"
            if candidate.final_rank is not None:
                retained = f"是（#{candidate.final_rank}）"
                row_class = "rag-trace-retained"
            elif candidate.final_ambiguous:
                retained = "无法区分"
                row_class = "rag-trace-ambiguous"
            else:
                retained = "否"
                row_class = ""
            preview = html.escape(_short(candidate.preview, 90) or "—")
            rows.append(
                "<tr class='{row_class}'>"
                "<td><details class='rag-trace-detail'><summary>{source}</summary>"
                "<dl><dt>Chunk ID</dt><dd>{chunk}</dd>"
                "<dt>检索原始分数</dt><dd>{orig_score}</dd>"
                "<dt>重排相关性分数</dt><dd>{rerank_score}</dd></dl>"
                "<p>{preview}</p></details></td>"
                "<td>{order} → {rerank_rank}</td><td>{change}</td><td>{retained}</td>"
                "</tr>".format(
                    row_class=row_class,
                    order=candidate.order,
                    source=html.escape(candidate.source),
                    chunk=html.escape(candidate.doc_id or "—"),
                    rerank_rank=rerank_rank,
                    change=change,
                    retained=retained,
                    orig_score=html.escape(_fmt_score(candidate.original_score, mode)),
                    rerank_score=html.escape(_fmt_score(candidate.rerank_score)),
                    preview=preview,
                )
            )
        table = (
            "<p>展开来源可查看分数与摘要。</p>"
            "<table class='rag-trace-table'>"
            "<thead><tr>"
            "<th scope='col'>来源</th>"
            f"<th scope='col' title='{html.escape(order_label)}到重排序位'>初排 → 重排</th>"
            "<th scope='col'>变化</th>"
            "<th scope='col'>最终保留</th>"
            "</tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table>"
            "<p style='font-size:12px'>"
            f"检索原始分数来自检索器返回的 score（{html.escape(mode_label)}；"
            "量纲/方向未在本任务独立核实，不做跨来源比较）；"
            "text 模式的 -1 占位显示为“未提供有效分数”。"
            "重排相关性分数按重排接口输出、越高越相关；两者不归一化成统一质量分。"
            "</p>"
        )
    else:
        table = "<p>候选为空，未生成前后对比表。</p>"

    if ambiguous_count:
        table += (
            f"<p style='font-size:12px'>有 {ambiguous_count} 条候选与最终返回中同 ID "
            "片段的身份无法可靠区分，标为“无法区分”；未猜测保留/淘汰。</p>"
        )

    # Final docs that did not match a candidate (e.g., post-processing).
    candidate_ids = {c.doc_id for c in candidates}
    unmatched = sum(1 for f in final_docs if f.doc_id not in candidate_ids)
    if unmatched:
        table += (
            f"<p style='font-size:12px'>最终返回中有 {unmatched} 条未在候选表中匹配到"
            "（可能由检索后处理添加），未重新计算业务选择。</p>"
        )

    content = (
        chain_html
        + "<p><b>本次指标</b></p>"
        + metrics_html
        + "<p><b>候选与最终结果对照</b>（共 "
        + str(len(candidates))
        + " 条候选）</p>"
        + table
        + "<p style='font-size:12px'>本块随本条回答保存，trace ID 只对应该次请求；"
        "不表示当前运行或上一问。</p>"
    )
    return _collapsible(f"本次检索过程 · {summary}", content)


def _collapsible(header: str, content: str) -> str:
    try:
        from ktem.utils.render import Render

        return Render.collapsible(header=header, content=content, open=False)
    except Exception:
        return (
            "<details class='evidence'><summary>"
            + header
            + "</summary>"
            + content
            + "</details><br>"
        )


def _dump_trace(trace: TraceState) -> None:
    directory = os.environ.get("RAG_RETRIEVAL_TRACE_DIR", "")
    if not directory:
        return
    primary = trace.primary_call()
    for call in trace.calls:
        if call is primary and trace.final_captured:
            call.final_docs = list(trace.final_docs)
        call.apply_final_marks()
    payload = {
        "trace_id": trace.trace_id,
        "status": trace.status,
        "error": trace.error,
        "calls": [
            {
                "mode": c.mode,
                "retrieval_ms": c.retrieval_ms,
                "rerank_enabled": c.rerank_enabled,
                "rerank_ms": c.rerank_ms,
                "rerank_error": c.rerank_error,
                "rerank_returned": c.rerank_returned,
                "candidates": [
                    {
                        "order": cand.order,
                        "occurrence": cand.occurrence,
                        "doc_id": cand.doc_id,
                        "source": cand.source,
                        "original_score": cand.original_score,
                        "rerank_rank": cand.rerank_rank,
                        "rerank_score": cand.rerank_score,
                        "final_rank": cand.final_rank,
                        "final_ambiguous": cand.final_ambiguous,
                    }
                    for cand in c.candidates
                ],
                "final_docs": [
                    {
                        "rank": f.rank,
                        "occurrence": f.occurrence,
                        "doc_id": f.doc_id,
                        "source": f.source,
                        "candidate_order": f.candidate_order,
                        "ambiguous": f.ambiguous,
                    }
                    for f in c.final_docs
                ],
                "error": c.error,
            }
            for c in trace.calls
        ],
        "final_docs": [
            {
                "rank": f.rank,
                "occurrence": f.occurrence,
                "doc_id": f.doc_id,
                "source": f.source,
                "candidate_order": f.candidate_order,
                "ambiguous": f.ambiguous,
            }
            for f in trace.final_docs
        ],
        "final_captured": trace.final_captured,
        "evidence_chars": trace.evidence_chars,
        "evidence_inputs": trace.evidence_inputs,
        "evidence_mode": trace.evidence_mode,
    }
    _write_json(Path(directory) / f"{trace.trace_id}.json", payload)


def _clear_payload(trace: TraceState) -> None:
    for call in trace.calls:
        call.candidates.clear()
        call.final_docs.clear()
        call._obj_to_candidate.clear()
    trace.final_docs.clear()


def iter_with_trace(original_gen, trace: TraceState):
    """Yield the original documents, then append the collapsed panel.

    Factored out so cancellation/exception cleanup can be tested without the
    real pipeline.  The return value of the original generator is preserved.
    """
    try:
        answer = None
        while True:
            # Scope the trace to this single advance. If two request
            # generators are interleaved in the same context, each next()
            # restores its own trace and leaves no value behind at yield.
            token = _current_trace.set(trace)
            try:
                doc = next(original_gen)
            except StopIteration as stop:
                answer = stop.value
                break
            finally:
                _current_trace.reset(token)
            yield doc
        trace.status = "completed"
        try:
            panel = render_panel(trace)
        except Exception as exc:
            trace.error = f"panel render failed: {type(exc).__name__}: {exc}"
            panel = None
        if panel:
            yield _info_doc(panel)
        return answer
    except GeneratorExit:
        trace.status = "cancelled"
        raise
    except Exception as exc:
        trace.status = "failed"
        trace.error = f"{type(exc).__name__}: {exc}"
        try:
            panel = render_panel(trace)
            if panel:
                yield _info_doc(panel)
        except Exception:
            pass
        raise
    finally:
        _dump_trace(trace)
        token = _current_trace.set(trace)
        try:
            original_gen.close()
        except Exception:
            pass
        finally:
            _current_trace.reset(token)
        _clear_payload(trace)


def _info_doc(content: str):
    from kotaemon.base import Document

    return Document(channel="info", content=content)


def _install_instance_trace_hooks(pipeline: Any, trace: TraceState) -> list:
    """Wrap this request's evidence/answering instances with the trace object.

    The class-level hooks can miss calls executed by theflow outside the
    ContextVar's context. This per-request instance wrapper passes the trace in
    a closure, so it does not depend on thread/async context propagation.
    Returns restore callables; failures are ignored (class hooks remain).
    """
    restorers: list = []

    def _evidence_inputs() -> Optional[int]:
        if trace.final_captured:
            return len(trace.final_docs)
        call = trace.primary_call()
        return len(call.final_docs) if call else None

    evidence_pipeline = getattr(pipeline, "evidence_pipeline", None)
    if evidence_pipeline is not None:
        original_run = getattr(evidence_pipeline, "run", None)
        if callable(original_run) and not getattr(
            original_run, "_rag_instance_trace", False
        ):

            def traced_instance_run(*args, **kwargs):
                result = original_run(*args, **kwargs)
                try:
                    _mode, evidence, _images = result.content
                    trace.evidence_chars = len(evidence or "")
                    trace.evidence_mode = str(_mode)
                    trace.evidence_inputs = _evidence_inputs()
                except Exception:
                    pass
                return result

            traced_instance_run._rag_instance_trace = True
            try:
                object.__setattr__(evidence_pipeline, "run", traced_instance_run)
                restorers.append(
                    lambda: object.__delattr__(evidence_pipeline, "run")
                )
            except Exception:
                pass

    answering_pipeline = getattr(pipeline, "answering_pipeline", None)
    if answering_pipeline is not None:
        original_stream = getattr(answering_pipeline, "stream", None)
        if callable(original_stream) and not getattr(
            original_stream, "_rag_instance_trace", False
        ):

            def traced_instance_answer_stream(*args, **kwargs):
                evidence = kwargs.get("evidence")
                if evidence is None and len(args) >= 2:
                    evidence = args[1]
                if isinstance(evidence, str):
                    trace.evidence_chars = len(evidence)
                    trace.evidence_mode = str(kwargs.get("evidence_mode", ""))
                    trace.evidence_inputs = _evidence_inputs()
                return (yield from original_stream(*args, **kwargs))

            traced_instance_answer_stream._rag_instance_trace = True
            try:
                object.__setattr__(
                    answering_pipeline, "stream", traced_instance_answer_stream
                )
                restorers.append(
                    lambda: object.__delattr__(answering_pipeline, "stream")
                )
            except Exception:
                pass

    return restorers


def _run_restorers(restorers: list) -> None:
    for restore in reversed(restorers):
        try:
            restore()
        except Exception:
            pass


def _source_markers_ok(module_name: str, required: tuple[str, ...]) -> bool:
    try:
        module = __import__(module_name, fromlist=["*"])
        path = Path(inspect.getfile(module))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != EXPECTED_SOURCE_SHA256[module_name]:
            _install_log(
                {
                    "status": "skipped",
                    "reason": f"{module_name} sha256 mismatch: {digest}",
                }
            )
            return False
        source = path.read_text(encoding="utf-8")
        missing = [token for token in required if token not in source]
        if missing:
            _install_log(
                {
                    "status": "skipped",
                    "reason": f"{module_name} missing markers: {missing}",
                }
            )
            return False
        return True
    except Exception as exc:
        _install_log(
            {
                "status": "error",
                "reason": f"{module_name}: {type(exc).__name__}: {exc}",
            }
        )
        return False


def activate() -> bool:
    """Import and patch the fixed-version call sites exactly once."""
    global _activated
    if _activated:
        return True

    if not (
        _source_markers_ok(
            "kotaemon.indices.vectorindex",
            ("first_round_top_k_mult", "rerankers", "_filter_docs"),
        )
        and _source_markers_ok(
            "ktem.reasoning.simple",
            ("class FullQAPipeline", "evidence_pipeline", "show_citations_and_addons"),
        )
        and _source_markers_ok(
            "kotaemon.indices.qa.format_context",
            ("class PrepareEvidencePipeline", "max_context_length", "evidence"),
        )
        and _source_markers_ok(
            "kotaemon.indices.qa.citation_qa",
            ("class AnswerWithContextPipeline", "def stream", "evidence"),
        )
        and _source_markers_ok(
            "kotaemon.indices.qa.citation_qa_inline",
            ("class AnswerWithInlineCitation", "def stream", "evidence"),
        )
    ):
        return False

    from kotaemon.indices.qa.citation_qa import AnswerWithContextPipeline
    from kotaemon.indices.qa.citation_qa_inline import AnswerWithInlineCitation
    from kotaemon.indices.qa.format_context import PrepareEvidencePipeline
    from kotaemon.indices.vectorindex import VectorRetrieval
    from ktem.reasoning.simple import FullQAPipeline

    original_run = VectorRetrieval.run
    original_filter = VectorRetrieval._filter_docs

    if not getattr(original_run, "_rag_trace_wrapped", False):

        def traced_run(self, *args, **kwargs):
            trace = _current_trace.get()
            if trace is None:
                return original_run(self, *args, **kwargs)
            call = trace.new_call(getattr(self, "retrieval_mode", "") or "")
            token = _current_call.set(call)
            started = time.perf_counter()
            try:
                docs = original_run(self, *args, **kwargs)
                call.capture_final(docs)
                return docs
            except Exception as exc:
                call.error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                call.retrieval_ms = (time.perf_counter() - started) * 1000.0
                _current_call.reset(token)

        traced_run._rag_trace_wrapped = True
        VectorRetrieval.run = traced_run

    if not getattr(original_filter, "_rag_trace_wrapped", False):

        def traced_filter(self, documents, top_k=None):
            call = _current_call.get()
            if call is not None and documents and not call.candidates:
                call.capture_candidates(list(documents))
            return original_filter(self, documents, top_k=top_k)

        traced_filter._rag_trace_wrapped = True
        VectorRetrieval._filter_docs = traced_filter

    original_evidence = PrepareEvidencePipeline.run

    if not getattr(original_evidence, "_rag_trace_wrapped", False):

        def traced_evidence(self, docs):
            trace = _current_trace.get()
            result = original_evidence(self, docs)
            if trace is not None:
                try:
                    evidence_mode, evidence, images = result.content
                    trace.evidence_chars = len(evidence or "")
                    trace.evidence_inputs = len(docs)
                    trace.evidence_mode = str(evidence_mode)
                except Exception:
                    pass
            return result

        traced_evidence._rag_trace_wrapped = True
        PrepareEvidencePipeline.run = traced_evidence

    # The evidence string handed to the answering pipeline is the closest
    # low-cost observation of the actual generation context. It is the text
    # after PrepareEvidencePipeline trimming; prompt assembly may trim again.
    for answer_cls in (AnswerWithContextPipeline, AnswerWithInlineCitation):
        original_answer_stream = answer_cls.stream
        if getattr(original_answer_stream, "_rag_trace_wrapped", False):
            continue

        def traced_answer_stream(
            self, *args, _original=original_answer_stream, **kwargs
        ):
            trace = _current_trace.get()
            evidence = kwargs.get("evidence")
            if evidence is None and len(args) >= 2:
                evidence = args[1]
            if trace is not None and isinstance(evidence, str):
                trace.evidence_chars = len(evidence)
                trace.evidence_mode = str(kwargs.get("evidence_mode", ""))
                if trace.final_captured:
                    trace.evidence_inputs = len(trace.final_docs)
                else:
                    call = trace.primary_call()
                    trace.evidence_inputs = len(call.final_docs) if call else None
            return (yield from _original(self, *args, **kwargs))

        traced_answer_stream._rag_trace_wrapped = True
        answer_cls.stream = traced_answer_stream

    original_retrieve = FullQAPipeline.retrieve

    if not getattr(original_retrieve, "_rag_trace_wrapped", False):

        def traced_retrieve(self, message, history):
            trace = _current_trace.get()
            docs, infos = original_retrieve(self, message, history)
            if trace is not None:
                call = trace.primary_call()
                if call is not None:
                    call.capture_final(docs)
                    call.apply_final_marks()
                trace.final_docs = (
                    call.final_docs if call is not None else []
                )
                trace.final_captured = True
            return docs, infos

        traced_retrieve._rag_trace_wrapped = True
        FullQAPipeline.retrieve = traced_retrieve

    original_stream = FullQAPipeline.stream

    if not getattr(original_stream, "_rag_trace_wrapped", False):

        def traced_stream(self, message, conv_id, history, **kwargs):
            trace = TraceState()
            restorers: list = []
            try:
                restorers = _install_instance_trace_hooks(self, trace)
                gen = original_stream(self, message, conv_id, history, **kwargs)
                # iter_with_trace scopes the ContextVar to each advance/close,
                # so interleaved request generators cannot leak into each other.
                return (yield from iter_with_trace(gen, trace))
            finally:
                _run_restorers(restorers)

        traced_stream._rag_trace_wrapped = True
        FullQAPipeline.stream = traced_stream

    # Reranker is our own adapter; a missing import must not break the app.
    rerank_status = "not-found"
    try:
        from dashscope_rerank import DashScopeReranking

        original_rerank = DashScopeReranking.run
        if not getattr(original_rerank, "_rag_trace_wrapped", False):

            def traced_rerank(self, documents, query):
                call = _current_call.get()
                if call is None:
                    return original_rerank(self, documents, query)
                call.capture_candidates(list(documents))
                started = time.perf_counter()
                try:
                    ordered = original_rerank(self, documents, query)
                    call.finish_rerank(
                        ordered, (time.perf_counter() - started) * 1000.0
                    )
                    return ordered
                except Exception as exc:
                    call.finish_rerank(
                        [],
                        (time.perf_counter() - started) * 1000.0,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    raise

            traced_rerank._rag_trace_wrapped = True
            DashScopeReranking.run = traced_rerank
        rerank_status = "ok"
    except Exception as exc:
        rerank_status = f"unavailable: {type(exc).__name__}: {exc}"

    _activated = True
    _install_log(
        {
            "status": "activated",
            "sources": EXPECTED_SOURCE_SHA256,
            "reranker_hook": rerank_status,
            "evidence_panel": True,
        }
    )
    return True


def install() -> None:
    """Schedule activation just before Gradio launches the app."""
    global _install_wrapped
    if _install_wrapped:
        return
    if not _env_flag("RAG_RETRIEVAL_TRACE", "0"):
        return
    try:
        import gradio as gr
    except Exception as exc:
        _install_log({"status": "error", "reason": f"gradio import: {exc}"})
        return
    if gr.__version__ != "4.39.0":
        _install_log({"status": "skipped", "reason": f"gradio {gr.__version__}"})
        return

    original_launch = gr.Blocks.launch

    def trace_launch(self, *args, **kwargs):
        activate()
        return original_launch(self, *args, **kwargs)

    trace_launch._rag_trace_wrapped = True
    gr.Blocks.launch = trace_launch
    _install_wrapped = True
    _install_log({"status": "scheduled", "gradio": gr.__version__})
