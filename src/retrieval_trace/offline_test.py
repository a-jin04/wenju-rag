"""Offline checks for the retrieval trace mapping/cleanup logic.

Run inside the fixed image (or any environment with the fixed package set):
    .venv/bin/python /probe/src/retrieval_trace/offline_test.py

These are synthetic stand-ins, not real QA results.
"""
from __future__ import annotations

import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import runtime_trace as rt  # noqa: E402


def _candidate(order, doc_id, occurrence, source="a.md", score=0.5, preview="text"):
    return rt.Candidate(
        order=order,
        occurrence=occurrence,
        doc_id=doc_id,
        source=source,
        original_score=score,
        preview=preview,
        doc_type="text",
    )


def _trace_with_candidates(candidates, final, rerank=None, error=None):
    trace = rt.TraceState()
    call = trace.new_call("vector")
    call.candidates = candidates
    if rerank is not None:
        call.rerank_enabled = True
        call.rerank_ms = 12.5
        call.rerank_returned = len(rerank)
        call.rerank_error = error
        for rank, (candidate, score) in enumerate(rerank, start=1):
            candidate.rerank_rank = rank
            candidate.rerank_score = score
    final_docs = []
    for rank, (doc_id, occ) in enumerate(final, start=1):
        match = next(
            (
                c
                for c in candidates
                if c.doc_id == doc_id and c.occurrence == occ
            ),
            None,
        )
        final_docs.append(
            rt.FinalDoc(
                rank=rank,
                occurrence=occ,
                doc_id=doc_id,
                source="a.md",
                candidate_order=match.order if match is not None else None,
            )
        )
    call.final_docs = final_docs
    trace.final_docs = list(call.final_docs)
    trace.final_captured = True
    trace.evidence_chars = 12345
    trace.evidence_inputs = len(final)
    return trace


def test_panel_duplicates_no_rerank():
    c1 = _candidate(1, "chunk-a", 0)
    c2 = _candidate(2, "chunk-a", 1)
    c3 = _candidate(3, "chunk-b", 0)
    trace = _trace_with_candidates([c1, c2, c3], [("chunk-a", 0), ("chunk-b", 0)])
    html = rt.render_panel(trace)
    assert "未启用重排" in html, html
    assert "唯一片段 2" in html and "另有 1 条重复" in html, html
    assert "最终返回 2 条" in html, html
    assert "是（#1）" in html and "是（#2）" in html, html
    assert "否" in html, html
    assert "最终检索返回 ≠ 实际生成上下文 ≠ 答案已引用" in html, html


def test_panel_rerank_and_change():
    c1 = _candidate(1, "chunk-a", 0)
    c2 = _candidate(2, "chunk-b", 0)
    c3 = _candidate(3, "chunk-c", 0)
    trace = _trace_with_candidates(
        [c1, c2, c3],
        [("chunk-c", 0), ("chunk-b", 0)],
        rerank=[(c3, 0.91), (c2, 0.71), (c1, 0.12)],
    )
    html = rt.render_panel(trace)
    assert "Qwen3-Rerank" in html, html
    assert "↑2" in html, html  # chunk-c: order 3 -> rerank rank 1
    assert "↓2" in html, html  # chunk-a: order 1 -> rerank rank 3
    assert "0.9100" in html and "0.5000" in html, html
    assert "重排 12 ms" in html or "重排 13 ms" in html, html


def test_panel_rerank_error():
    c1 = _candidate(1, "chunk-a", 0)
    trace = _trace_with_candidates(
        [c1], [("chunk-a", 0)], rerank=[], error="RuntimeError: boom"
    )
    html = rt.render_panel(trace)
    assert "重排失败" in html and "boom" in html, html


def test_panel_empty_and_no_calls():
    trace = rt.TraceState()
    html = rt.render_panel(trace)
    assert "本次未采集到检索过程" in html, html
    trace2 = rt.TraceState()
    trace2.new_call("vector")
    html2 = rt.render_panel(trace2)
    assert "候选为空" in html2 or "未采集到候选" in html2, html2


def test_escaping_and_preview_limit():
    c1 = _candidate(
        1,
        "chunk-<script>",
        0,
        source="<img src=x onerror=alert(1)>.md",
        preview="<script>alert(1)</script>" + ("x" * 200),
    )
    trace = _trace_with_candidates([c1], [("chunk-<script>", 0)])
    html = rt.render_panel(trace)
    assert "<script>alert(1)</script>" not in html, html
    assert "&lt;script&gt;" in html, html
    assert "x" * 120 not in html, html
    assert "…" in html, html


def test_context_isolation():
    results = {}
    barrier = threading.Barrier(2)

    def worker(name):
        trace = rt.TraceState()
        token = rt._current_trace.set(trace)
        barrier.wait()
        results[name] = rt._current_trace.get().trace_id
        rt._current_trace.reset(token)

    threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results["a"] != results["b"], results


def test_cancellation_cleanup():
    trace = rt.TraceState()
    call = trace.new_call("vector")
    call.candidates = [_candidate(1, "chunk-a", 0)]

    def gen():
        yield object()
        yield object()
        return "answer"

    wrapped = rt.iter_with_trace(gen(), trace)
    next(wrapped)
    wrapped.close()
    assert trace.status == "cancelled", trace.status
    assert not call.candidates, "candidate payload should be cleared"


def test_exception_cleanup():
    trace = rt.TraceState()
    trace.new_call("vector")

    def gen():
        raise ValueError("bad retrieval")
        yield  # pragma: no cover

    wrapped = rt.iter_with_trace(gen(), trace)
    saw_panel = False
    try:
        while True:
            next(wrapped)
            saw_panel = True
    except StopIteration:
        raise AssertionError("exception should propagate")
    except ValueError:
        pass
    assert saw_panel, "a failure panel should be yielded before re-raising"
    assert trace.status == "failed"
    assert "bad retrieval" in (trace.error or "")


def test_instance_hooks_capture_evidence():
    import types

    class Ev:
        def run(self, docs):
            return types.SimpleNamespace(content=("text", "E" * 10, []))

    class Ans:
        def stream(self, *args, **kwargs):
            yield "x"
            return "answer"

    pipeline = types.SimpleNamespace(
        evidence_pipeline=Ev(), answering_pipeline=Ans()
    )
    trace = rt.TraceState()
    trace.final_captured = True
    trace.final_docs = [
        rt.FinalDoc(rank=1, occurrence=0, doc_id="d", source="a.md")
    ]
    restorers = rt._install_instance_trace_hooks(pipeline, trace)
    assert len(restorers) == 2, restorers
    pipeline.evidence_pipeline.run([])
    assert trace.evidence_chars == 10, trace.evidence_chars
    assert trace.evidence_inputs == 1, trace.evidence_inputs
    list(pipeline.answering_pipeline.stream(question="q", evidence="E" * 7))
    assert trace.evidence_chars == 7, trace.evidence_chars
    rt._run_restorers(restorers)
    assert not getattr(pipeline.evidence_pipeline.run, "_rag_instance_trace", False)
    assert not getattr(pipeline.answering_pipeline.stream, "_rag_instance_trace", False)


def test_duplicate_final_occurrence():
    c1 = _candidate(1, "same", 0)
    c2 = _candidate(2, "same", 1)
    trace = _trace_with_candidates([c1, c2], [("same", 1)])
    html = rt.render_panel(trace)
    assert "是（#1）" in html, html
    assert "否" in html, html


class FakeDoc:
    def __init__(self, doc_id, text="HTTPX text"):
        self.doc_id = doc_id
        self.text = text
        self.metadata = {"file_name": "a.md"}
        self.score = 0.5


def test_duplicate_reversed_rerank_only_second():
    d1 = FakeDoc("same", "first")
    d2 = FakeDoc("same", "second")
    trace = rt.TraceState()
    call = trace.new_call("vector")
    call.capture_candidates([d1, d2])
    call.finish_rerank([d2, d1], 1.0)
    call.capture_final([d2])
    trace.final_docs = list(call.final_docs)
    trace.final_captured = True
    call.apply_final_marks()

    marks = [
        (c.order, c.rerank_rank, c.final_rank, c.final_ambiguous)
        for c in call.candidates
    ]
    assert marks == [(1, 2, None, False), (2, 1, 1, False)], marks
    assert call.final_docs[0].candidate_order == 2, call.final_docs

    html = rt.render_panel(trace)
    assert html.count("是（#1）") == 1, html
    assert "否" in html, html

    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        os.environ["RAG_RETRIEVAL_TRACE_DIR"] = directory
        try:
            rt._dump_trace(trace)
            files = os.listdir(directory)
            payload = json.load(
                open(os.path.join(directory, files[0]), encoding="utf-8")
            )
            candidates = payload["calls"][0]["candidates"]
            assert candidates[0]["final_rank"] is None
            assert candidates[1]["final_rank"] == 1
            assert payload["final_docs"][0]["candidate_order"] == 2
        finally:
            os.environ.pop("RAG_RETRIEVAL_TRACE_DIR", None)


def test_duplicate_ambiguous_marked():
    d1 = FakeDoc("same", "first")
    d2 = FakeDoc("same", "second")
    copy = FakeDoc("same", "second")  # same ID, different object
    trace = rt.TraceState()
    call = trace.new_call("vector")
    call.capture_candidates([d1, d2])
    call.finish_rerank([d2, d1], 1.0)
    call.capture_final([copy])
    trace.final_docs = list(call.final_docs)
    trace.final_captured = True
    call.apply_final_marks()

    assert all(c.final_rank is None for c in call.candidates)
    assert all(c.final_ambiguous for c in call.candidates)
    assert call.final_docs[0].ambiguous is True
    html = rt.render_panel(trace)
    assert html.count("无法区分") >= 2, html
    assert "保留标记" in html, html


def _make_generator(name, log):
    def gen():
        for index in range(2):
            trace = rt._current_trace.get()
            log.append(
                (name, index, trace.trace_id if trace is not None else None)
            )
            yield f"{name}{index}"
        return name

    return gen()


def test_interleaved_generators_do_not_leak_trace():
    log = []
    trace_a = rt.TraceState()
    trace_b = rt.TraceState()
    gen_a = rt.iter_with_trace(_make_generator("A", log), trace_a)
    gen_b = rt.iter_with_trace(_make_generator("B", log), trace_b)

    next(gen_a)
    assert rt._current_trace.get() is None
    next(gen_b)
    assert rt._current_trace.get() is None
    next(gen_a)
    assert rt._current_trace.get() is None
    next(gen_b)
    assert rt._current_trace.get() is None

    for gen in (gen_a, gen_b):
        try:
            while True:
                next(gen)
        except StopIteration:
            pass

    for name, index, seen in log:
        expected = trace_a.trace_id if name == "A" else trace_b.trace_id
        assert seen == expected, (name, index, seen, expected)
    assert trace_a.status == "completed" and trace_b.status == "completed"
    assert rt._current_trace.get() is None


def test_traced_stream_interleaved_real_wrapper():
    """Exercise the actual patched FullQAPipeline.stream wrapper."""
    import types

    from kotaemon.base import Document
    from ktem.reasoning.simple import FullQAPipeline

    assert rt.activate(), "activate failed"
    seen = []

    class Answering:
        def __init__(self, name):
            self.name = name

        def stream(self, *args, **kwargs):
            for index in range(2):
                trace = rt._current_trace.get()
                seen.append(
                    (
                        self.name,
                        index,
                        trace.trace_id if trace is not None else None,
                    )
                )
                yield Document(channel="chat", content="x")
            return types.SimpleNamespace(text="answer", metadata={})

    class Evidence:
        def __call__(self, docs):
            return types.SimpleNamespace(content=("text", "", []))

    class FakePipeline:
        use_rewrite = False
        retrievers = []

        def __init__(self, name):
            self.answering_pipeline = Answering(name)
            self.evidence_pipeline = Evidence()

        def retrieve(self, message, history):
            return [], []

        def show_citations_and_addons(self, answer, docs, question):
            if False:
                yield None

    pipe_a = FakePipeline("A")
    pipe_b = FakePipeline("B")
    gen_a = FullQAPipeline.stream(pipe_a, "q", "conv", [])
    gen_b = FullQAPipeline.stream(pipe_b, "q", "conv", [])

    next(gen_a)
    assert rt._current_trace.get() is None
    next(gen_b)
    assert rt._current_trace.get() is None
    next(gen_a)
    assert rt._current_trace.get() is None
    next(gen_b)
    assert rt._current_trace.get() is None

    for gen in (gen_a, gen_b):
        try:
            while True:
                next(gen)
        except StopIteration:
            pass

    ids = {item[0]: item[2] for item in seen[:2]}
    assert ids.get("A") and ids.get("B") and ids["A"] != ids["B"], seen
    for name, index, seen_id in seen:
        expected = ids[name]
        assert seen_id == expected, (name, index, seen_id, expected)
    assert rt._current_trace.get() is None

    # Non-LIFO close through the real wrapper: close C, then continue D.
    pipe_c = FakePipeline("C")
    pipe_d = FakePipeline("D")
    gen_c = FullQAPipeline.stream(pipe_c, "q", "conv", [])
    gen_d = FullQAPipeline.stream(pipe_d, "q", "conv", [])
    next(gen_c)
    next(gen_d)
    gen_c.close()
    assert rt._current_trace.get() is None
    next(gen_d)
    assert rt._current_trace.get() is None
    gen_d.close()
    assert rt._current_trace.get() is None
    c_entries = [item for item in seen if item[0] == "C"]
    d_entries = [item for item in seen if item[0] == "D"]
    assert c_entries and d_entries, seen
    assert all(item[2] == c_entries[0][2] for item in c_entries), c_entries
    assert all(item[2] == d_entries[0][2] for item in d_entries), d_entries
    assert c_entries[0][2] != d_entries[0][2], (c_entries, d_entries)


def test_non_lifo_close_and_next_request():
    trace_a = rt.TraceState()
    trace_b = rt.TraceState()
    log = []
    gen_a = rt.iter_with_trace(_make_generator("A", log), trace_a)
    gen_b = rt.iter_with_trace(_make_generator("B", log), trace_b)
    next(gen_a)
    next(gen_b)
    gen_a.close()
    assert trace_a.status == "cancelled", trace_a.status
    assert rt._current_trace.get() is None

    # B must still see its own trace after A is closed out of order.
    next(gen_b)
    assert rt._current_trace.get() is None
    gen_b.close()
    assert trace_b.status == "cancelled", trace_b.status
    assert rt._current_trace.get() is None

    # A subsequent request starts with a fresh trace.
    trace_c = rt.TraceState()
    log_c = []
    gen_c = rt.iter_with_trace(_make_generator("C", log_c), trace_c)
    next(gen_c)
    assert log_c[0][2] == trace_c.trace_id, log_c
    gen_c.close()
    assert rt._current_trace.get() is None


def test_instance_hooks_isolated_between_requests():
    import types

    class Ev:
        def __init__(self, size):
            self.size = size

        def run(self, docs):
            return types.SimpleNamespace(content=("text", "E" * self.size, []))

    class Ans:
        def stream(self, *args, **kwargs):
            yield "x"
            return "answer"

    pipe_a = types.SimpleNamespace(
        evidence_pipeline=Ev(3), answering_pipeline=Ans()
    )
    pipe_b = types.SimpleNamespace(
        evidence_pipeline=Ev(5), answering_pipeline=Ans()
    )
    trace_a = rt.TraceState()
    trace_b = rt.TraceState()
    restorers_a = rt._install_instance_trace_hooks(pipe_a, trace_a)
    restorers_b = rt._install_instance_trace_hooks(pipe_b, trace_b)
    pipe_a.evidence_pipeline.run([])
    pipe_b.evidence_pipeline.run([])
    assert trace_a.evidence_chars == 3, trace_a.evidence_chars
    assert trace_b.evidence_chars == 5, trace_b.evidence_chars
    rt._run_restorers(restorers_a)
    rt._run_restorers(restorers_b)
    assert not getattr(pipe_a.evidence_pipeline.run, "_rag_instance_trace", False)
    assert not getattr(pipe_b.evidence_pipeline.run, "_rag_instance_trace", False)


def main():
    tests = [
        test_panel_duplicates_no_rerank,
        test_panel_rerank_and_change,
        test_panel_rerank_error,
        test_panel_empty_and_no_calls,
        test_escaping_and_preview_limit,
        test_context_isolation,
        test_cancellation_cleanup,
        test_exception_cleanup,
        test_instance_hooks_capture_evidence,
        test_duplicate_final_occurrence,
        test_duplicate_reversed_rerank_only_second,
        test_duplicate_ambiguous_marked,
        test_interleaved_generators_do_not_leak_trace,
        test_traced_stream_interleaved_real_wrapper,
        test_non_lifo_close_and_next_request,
        test_instance_hooks_isolated_between_requests,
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
