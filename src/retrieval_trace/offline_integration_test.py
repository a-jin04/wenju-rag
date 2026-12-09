"""Offline integration checks with fake retrieval/rerank components.

Run inside the fixed image:
    TIKTOKEN_CACHE_DIR=/probe/runtime/r005/tiktoken_cache \
    HF_HUB_OFFLINE=1 PYTHONPATH=/probe/src/rerankers:/probe/src/retrieval_trace \
    .venv/bin/python /probe/src/retrieval_trace/offline_integration_test.py

These are synthetic stand-ins. They verify hook wiring, candidate/final joins,
no extra provider calls (fake counters), and text/hybrid/no-rerank branches.
They are not real QA results.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from theflow.settings import settings as flow_settings  # noqa: E402

flow_settings.MIDDLEWARE["default"] = [
    item
    for item in flow_settings.MIDDLEWARE["default"]
    if "CachingMiddleware" not in item
]

import dashscope_rerank  # noqa: E402
import runtime_trace as rt  # noqa: E402
from kotaemon.base import Document  # noqa: E402
from kotaemon.indices.vectorindex import VectorRetrieval  # noqa: E402


class EmbOut:
    def __init__(self):
        self.embedding = [0.1, 0.2, 0.3]


class FakeEmbedding:
    def __init__(self):
        self.calls = 0

    def __call__(self, text):
        self.calls += 1
        return [EmbOut()]


class FakeVectorStore:
    def __init__(self, count=20):
        self.count = count
        self.calls = 0

    def query(self, embedding, top_k=1, doc_ids=None, **kwargs):
        self.calls += 1
        ids = [f"chunk-{i}" for i in range(min(self.count, top_k))]
        return [], [1.0 - i * 0.01 for i in range(len(ids))], ids


class FakeDocStore:
    def __init__(self, text_count=20, query_count=6):
        self.text_count = text_count
        self.query_count = query_count
        self.get_calls = 0
        self.query_calls = 0

    def get(self, ids):
        self.get_calls += 1
        return [
            Document(
                id_=doc_id,
                text=f"HTTPX document text for {doc_id}",
                metadata={"file_name": "doc.md", "page_label": 1},
            )
            for doc_id in ids
        ]

    def query(self, query, top_k=1, doc_ids=None, **kwargs):
        self.query_calls += 1
        return [
            Document(
                id_=f"fts-{i}",
                text=f"full text result {i}",
                metadata={"file_name": "fts.md"},
            )
            for i in range(min(self.query_count, top_k))
        ]


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeRerankHTTP:
    def __init__(self):
        self.calls = 0
        self.last_documents = 0

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls += 1
        documents = json["input"]["documents"]
        self.last_documents = len(documents)
        results = [
            {"index": index, "relevance_score": 1.0 - index * 0.02}
            for index in range(len(documents))
        ]
        return FakeResponse({"output": {"results": results}})


def make_retriever(rerankers, mode="vector", emb=None, vs=None, ds=None):
    return VectorRetrieval(
        embedding=emb or FakeEmbedding(),
        vector_store=vs or FakeVectorStore(),
        doc_store=ds or FakeDocStore(),
        rerankers=rerankers,
        top_k=5,
        first_round_top_k_mult=4,
        retrieval_mode=mode,
    )


def run(no_trace_retriever, trace_retriever, **kwargs):
    docs_off = no_trace_retriever("query", do_extend=True, **kwargs)
    trace = rt.TraceState()
    token = rt._current_trace.set(trace)
    try:
        docs_on = trace_retriever("query", do_extend=True, **kwargs)
    finally:
        rt._current_trace.reset(token)
    return docs_off, docs_on, trace


def ids(docs):
    return [(doc.doc_id, round(float(doc.score), 6)) for doc in docs]


def test_rerank_on_off_and_no_extra_calls():
    http = FakeRerankHTTP()
    original_post = dashscope_rerank.httpx.post
    dashscope_rerank.httpx.post = http.post
    try:
        adapter = dashscope_rerank.DashScopeReranking(
            endpoint_url="https://fake.local/rerank",
            model_name="qwen3-rerank",
            api_key="offline",
        )
        emb_off, emb_on = FakeEmbedding(), FakeEmbedding()
        retriever_off = make_retriever([adapter], emb=emb_off)
        retriever_on = make_retriever([adapter], emb=emb_on)

        docs_off, docs_on, trace = run(retriever_off, retriever_on)

        assert http.calls == 2, http.calls  # one per run, no extra trace call
        assert emb_off.calls == 1 and emb_on.calls == 1, (
            emb_off.calls,
            emb_on.calls,
        )
        assert ids(docs_off) == ids(docs_on), (ids(docs_off), ids(docs_on))

        call = trace.calls[0]
        assert len(call.candidates) == 20, len(call.candidates)
        assert call.rerank_enabled and call.rerank_ms is not None
        assert call.rerank_returned == 20
        assert len(call.final_docs) == 5, len(call.final_docs)
        assert all(c.rerank_rank is not None for c in call.candidates)
        html = rt.render_panel(trace)
        assert sum(1 for c in call.candidates if c.final_rank) == 5
        assert "候选 20" in html and "最终返回 5 条" in html, html
        assert "Qwen3-Rerank" in html and "已包含在总耗时内" in html, html
    finally:
        dashscope_rerank.httpx.post = original_post


def test_no_rerank_branch():
    emb = FakeEmbedding()
    retriever = make_retriever([], emb=emb)
    trace = rt.TraceState()
    token = rt._current_trace.set(trace)
    try:
        docs = retriever("query", do_extend=True)
    finally:
        rt._current_trace.reset(token)
    assert len(docs) == 5
    call = trace.calls[0]
    assert len(call.candidates) == 20
    assert not call.rerank_enabled
    html = rt.render_panel(trace)
    assert "未启用重排" in html, html


def test_text_branch_scores():
    ds = FakeDocStore(query_count=8)
    retriever = make_retriever([], mode="text", ds=ds)
    trace = rt.TraceState()
    token = rt._current_trace.set(trace)
    try:
        docs = retriever("query", do_extend=True, scope=["file-1"])
    finally:
        rt._current_trace.reset(token)
    assert len(docs) == 5
    call = trace.calls[0]
    assert call.mode == "text"
    assert len(call.candidates) == 8
    html = rt.render_panel(trace)
    assert "未提供有效分数" in html, html
    assert "全文候选序位" in html, html


def test_hybrid_branch_and_thread_capture():
    vs = FakeVectorStore(count=10)
    ds = FakeDocStore(query_count=6)
    retriever = make_retriever([], mode="hybrid", vs=vs, ds=ds)
    trace = rt.TraceState()
    token = rt._current_trace.set(trace)
    try:
        docs = retriever("query", do_extend=True, scope=["file-1"])
    finally:
        rt._current_trace.reset(token)
    assert len(docs) == 5
    call = trace.calls[0]
    assert call.mode == "hybrid"
    assert len(call.candidates) > 0
    html = rt.render_panel(trace)
    assert "混合候选序位" in html, html


def test_evidence_length_capture():
    from kotaemon.indices.qa.format_context import PrepareEvidencePipeline

    trace = rt.TraceState()
    token = rt._current_trace.set(trace)
    try:
        docs = [
            Document(id_=f"d{i}", text="HTTPX timeout text " * 20, metadata={})
            for i in range(3)
        ]
        PrepareEvidencePipeline().run(docs)
    finally:
        rt._current_trace.reset(token)
    assert trace.evidence_chars and trace.evidence_chars > 0, trace.evidence_chars
    assert trace.evidence_inputs == 3, trace.evidence_inputs


def test_instance_hook_with_real_evidence_pipeline():
    from ktem.reasoning.simple import FullQAPipeline
    from kotaemon.indices.qa.citation_qa_inline import AnswerWithInlineCitation

    pipeline = FullQAPipeline(
        retrievers=[], answering_pipeline=AnswerWithInlineCitation()
    )
    trace = rt.TraceState()
    trace.final_captured = True
    trace.final_docs = [
        rt.FinalDoc(rank=1, occurrence=0, doc_id="d1", source="a.md")
    ]
    restorers = rt._install_instance_trace_hooks(pipeline, trace)
    try:
        docs = [
            Document(id_="d1", text="HTTPX evidence text " * 30, metadata={})
        ]
        pipeline.evidence_pipeline(docs)
    finally:
        rt._run_restorers(restorers)
    assert trace.evidence_chars and trace.evidence_chars > 0, trace.evidence_chars
    assert trace.evidence_inputs == 1, trace.evidence_inputs


def test_dump_has_no_text():
    import tempfile

    trace = rt.TraceState()
    call = trace.new_call("vector")
    call.candidates = [
        rt.Candidate(
            order=1,
            occurrence=0,
            doc_id="chunk-a",
            source="a.md",
            original_score=0.7,
            preview="SECRET DOCUMENT TEXT",
            doc_type="text",
        )
    ]
    call.final_docs = [rt.FinalDoc(rank=1, occurrence=0, doc_id="chunk-a", source="a.md")]
    trace.final_docs = list(call.final_docs)
    trace.final_captured = True
    with tempfile.TemporaryDirectory() as directory:
        os.environ["RAG_RETRIEVAL_TRACE_DIR"] = directory
        try:
            rt._dump_trace(trace)
            files = os.listdir(directory)
            assert len(files) == 1, files
            payload = json.load(open(os.path.join(directory, files[0]), encoding="utf-8"))
            raw = json.dumps(payload, ensure_ascii=False)
            assert "SECRET DOCUMENT TEXT" not in raw, raw
            assert "preview" not in payload["calls"][0]["candidates"][0], payload
        finally:
            os.environ.pop("RAG_RETRIEVAL_TRACE_DIR", None)


def main():
    assert rt.activate(), "activate failed"
    tests = [
        test_rerank_on_off_and_no_extra_calls,
        test_no_rerank_branch,
        test_text_branch_scores,
        test_hybrid_branch_and_thread_capture,
        test_evidence_length_capture,
        test_instance_hook_with_real_evidence_pipeline,
        test_dump_has_no_text,
    ]
    failures = []
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as exc:
            failures.append((test.__name__, exc))
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(json.dumps({"passed": len(tests) - len(failures), "failed": len(failures)}))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
