"""Offline metric reproduction for the frozen HTTPX set (no model calls).

R003: recomputes metrics from the persisted raw chunk text.
R004: re-aggregates the already stored baseline/reranked scoring fields; it does
not re-read the raw candidate text. Raw candidates/rerank responses live under
runtime/r004/candidates/ and runtime/r004/rerank_raw/.
Evidence matching uses normalized whitespace substring containment.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = ROOT / "eval" / "httpx_questions_v2.jsonl"
FACTS = ROOT / "eval" / "httpx_fact_groups_v1.json"


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def load_questions():
    rows = [json.loads(l) for l in QUESTIONS.read_text(encoding="utf-8").splitlines() if l.strip()]
    for q in rows:
        q["_frag_norms"] = [norm(f["text"]) for f in q["evidence_fragments"]]
    return {q["id"]: q for q in rows}


def score_items(items, q, groups):
    seen, ev_rank, cf_rank = set(), None, None
    for rank, item in enumerate(items, start=1):
        nt = norm(item["text"])
        hits = [i for i, f in enumerate(q["_frag_norms"]) if f and f in nt]
        if hits and ev_rank is None:
            ev_rank = rank
        seen.update(hits)
        if cf_rank is None and groups and all(any(i in seen for i in g) for g in groups):
            cf_rank = rank
    return ev_rank, cf_rank


def summarize(rows, qmap, facts):
    answerable = [r for r in rows if r["id"] != "HX-Q19"]
    ev3 = ev5 = cf3 = cf5 = 0
    rr = 0.0
    for r in answerable:
        q = qmap[r["id"]]
        items = r.get("baseline") or r["results"]
        if "baseline" in r:  # R004 rerank row: use the same candidate top5 sides separately
            continue
        ev, cf = score_items(items[:5], q, facts.get(r["id"], []))
        ev3 += bool(ev and ev <= 3)
        ev5 += bool(ev and ev <= 5)
        cf3 += bool(cf and cf <= 3)
        cf5 += bool(cf and cf <= 5)
        rr += (1.0 / ev) if ev else 0.0
    return {"n": len(answerable), "evidence@3": ev3, "evidence@5": ev5,
            "complete@3": cf3, "complete@5": cf5,
            "mrr": round(rr / len(answerable), 4) if answerable else 0.0}


def main():
    qmap = load_questions()
    facts = json.loads(FACTS.read_text(encoding="utf-8"))["groups"]
    for mode in ("text", "vector", "hybrid"):
        path = ROOT / "reports" / "R003" / "retrieval_runs" / f"{mode}.jsonl"
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        counts = Counter(len(r["results"]) for r in rows)
        print("R003", mode, "rows", len(rows), "results", sum(len(r["results"]) for r in rows),
              "answerable_results", sum(len(r["results"]) for r in rows if r["id"] != "HX-Q19"),
              summarize(rows, qmap, facts))

    r4 = ROOT / "reports" / "R004" / "rerank_results.jsonl"
    if r4.exists():
        rows = [json.loads(l) for l in r4.read_text(encoding="utf-8").splitlines() if l.strip()]
        answerable = [r for r in rows if r["id"] != "HX-Q19"]
        for side in ("baseline", "reranked"):
            ev3 = ev5 = cf3 = cf5 = 0
            rr = 0.0
            for r in answerable:
                s = r[side]
                ev3 += bool(s["evidence_hit_at_3"])
                ev5 += bool(s["evidence_hit_at_5"])
                cf3 += bool(s["complete_fact_at_3"])
                cf5 += bool(s["complete_fact_at_5"])
                rr += (1.0 / s["evidence_hit_rank"]) if s["evidence_hit_rank"] else 0.0
            print("R004", side, {"n": len(answerable), "evidence@3": ev3, "evidence@5": ev5,
                                 "complete@3": cf3, "complete@5": cf5,
                                 "mrr": round(rr / len(answerable), 4)})


if __name__ == "__main__":
    main()
