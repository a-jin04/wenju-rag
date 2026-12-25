"""Standalone readable, directly quoted excerpts. No generated answer or support score."""
from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wenju import CorpusProfile, Rejected, digest, load_profile, query_tokens, search, tokens

MAX_EXCERPTS = 3


def _line_info(hit: dict, physical: int, line: str, matched: list[str]) -> dict:
    return {"file": hit["file"], "line_start": physical, "line_end": physical,
            "excerpt": line, "excerpt_sha256": digest(line), "source_sha256": hit["source_sha256"],
            "chunk_id": hit["chunk_id"], "raw_hit_rank": hit["rank"], "matched_terms": matched}


def reading_packet(data_dir: Path, query: str, profile: CorpusProfile | None = None,
                   *, keep_line: Callable[[dict], bool] | None = None) -> dict:
    base = {"schema_version": 1, "mode": "offline_exact_excerpt", "query": query,
            "generated_answer": False, "model_requests": 0,
            "semantic_support_checked": False, "absence_in_corpus_proven": False}
    if not 1 <= len(query.strip()) <= 500 or len(set(query_tokens(query))) > 64:
        return {**base, "state": "invalid_request", "reason": "invalid_query_size", "citations": [],
                "text": "请给出一个非空且不超过 500 字符的查询，缩短关键词后再试。"}
    try:
        trace = search(data_dir, query) if profile is None else search(data_dir, query, profile)
    except (Rejected, OSError, sqlite3.Error, UnicodeError) as exc:
        reason = str(exc) if isinstance(exc, Rejected) else type(exc).__name__
        return {**base, "state": "execution_failed", "reason": reason, "citations": [],
                "text": "本次没有完成检索，请检查独立索引是否存在且可读。不能据此判断资料是否有答案。"}

    terms = set(trace["query_terms"])
    minimum = min(2, len(terms))
    marks, weak_marks = {}, {}
    # Select whole physical lines from actual returned passages. No rewritten wording.
    for hit in trace["hits"]:
        lines = hit["excerpt"].split("\n")
        if len(lines) != hit["line_end"] - hit["line_start"] + 1:
            return {**base, "state": "execution_failed", "reason": "source_line_binding_invalid",
                    "citations": [], "text": "检索片段的行号对不上，已停止显示原文。"}
        for offset, line in enumerate(lines):
            matched = sorted(terms & set(tokens(line)))
            if not matched:
                continue
            physical = hit["line_start"] + offset
            marker = (hit["file"], physical)
            # Apply a known query constraint before the display cap so a late
            # valid line in a returned passage is not hidden by invalid lines.
            if keep_line is not None and not keep_line(_line_info(hit, physical, line, matched)):
                continue
            # A Chinese question often contributes one meaningful two-character
            # match. Keep at most one such clue when no stronger line exists.
            if len(matched) < minimum:
                if len(matched) == 1 and matched[0].startswith("han2:"):
                    weak_marks.setdefault(marker, (hit, line, matched))
                continue
            marks.setdefault(marker, (hit, line, matched))
    weak = not marks and bool(weak_marks)
    order = sorted((weak_marks if weak else marks).items(),
                   key=lambda pair: (-len(pair[1][2]), pair[1][0]["rank"], pair[0]))
    citations = []
    for i, ((_, physical), (hit, line, matched)) in enumerate(order[:1 if weak else MAX_EXCERPTS], 1):
        citations.append({"label": f"【{i}】", **_line_info(hit, physical, line, matched)})
    identity = {"scope_commit": trace["scope_commit"], "retrieval_state": trace["state"],
                "raw_candidate_count_shown": len(trace["hits"]), "weak_literal_match":weak}
    if "corpus_id" in trace:
        identity.update(corpus_id=trace["corpus_id"], profile_sha256=trace["profile_sha256"])
    if not citations:
        return {**base, **identity, "state": "no_citable_excerpt",
                "reason": "no_supported_literal_terms" if not terms else "no_line_with_enough_literal_matches",
                "citations": [], "text": "本轮字面检索没有找到可引用的原文。可能是用词没有匹配，不能据此说资料没有答案。"}
    lines = [f'{c["label"]} {c["file"]}:{c["line_start"]} {c["excerpt"]}' for c in citations]
    return {**base, **identity, "state": "excerpts_available", "citations": citations,
            "text": "下面是本轮检索到的原文摘录，未生成答案，也未核对语义是否支持结论。\n" + "\n".join(lines)}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, required=True)
    p.add_argument("--query", required=True)
    p.add_argument("--profile", type=Path, help="Read-only pinned Markdown corpus manifest")
    args = p.parse_args()
    try:
        profile = None if args.profile is None else load_profile(args.profile)
    except (Rejected, OSError, UnicodeError):
        print(json.dumps({"state": "execution_failed", "reason": "invalid_local_profile", "model_requests": 0}))
        return 2
    state = reading_packet(args.data_dir, args.query, profile)
    print(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 2 if state["state"] in ("execution_failed", "invalid_request") else 0


if __name__ == "__main__":
    raise SystemExit(main())

