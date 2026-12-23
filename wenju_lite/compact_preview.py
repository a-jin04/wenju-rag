"""Local, deterministic short-preview evidence from actually ranked Markdown windows.

This never reads an answer key, fetches a URL, or sends a query. It chooses
complete original physical lines and keeps the real raw-hit provenance.
"""
from __future__ import annotations

from collections import Counter
import math
import re

STOP = frozenset((
    "a an and are as at be can could did do does for from had has have how i if in is it its just "
    "may me my of on only or should so that the then there these this to use was what when where "
    "which who will with would you your"
).split())
MODE = "deduplicated_lexical_line_preview_v2"
MAX_LINES = 3
MAX_LINE_UTF8 = 1000
MAX_REQUEST_UTF8 = 4096
SCOPE_SUFFIXES = {"guide", "manual", "documentation", "docs", "handbook", "corpus"}
META_KEYS = frozenset((
    "title", "description", "keywords", "facebookimage", "twitterimage", "hidden", "section",
    "tableofcontents", "sidebar", "tags",
))
EMPTY_OR_MARKUP = re.compile(r"(?i)^(?:#{1,6}(?:\s|$)|<[/]?(?:video|source|img)\b|!\[|"
                             r"(?:\x60{3,}|~{3,})|\[[-\w. ]+\]:\s)")


def informative(text, tokenizer):
    return {w.replace("-", "").replace("_", "") for w in tokenizer(text) if w not in STOP and len(w) > 1}


def eligible(line, line_number):
    plain = line.strip()
    if not 24 <= len(plain) or len(line.encode("utf-8")) > MAX_LINE_UTF8 or EMPTY_OR_MARKUP.search(plain):
        return False
    if line_number <= 24 and plain.partition(":")[0].casefold() in META_KEYS:
        return False
    return True


def scoped_query(query, corpus_id):
    # A contiguous scope phrase already supplied by the selected profile is not
    # a retrieval clue. Suppress only that phrase in lexical scoring, never in
    # the user's original question. For unrelated IDs/words, change nothing.
    names = (corpus_id or "").split("-")
    while names and names[-1] in SCOPE_SUFFIXES:
        names.pop()
    if len(names) < 2:
        return query
    span = r"(?<![A-Za-z0-9_-])" + r"[\s-]+".join(re.escape(n) for n in names) + r"(?![A-Za-z0-9_-])"
    return re.sub(span, " ", query, flags=re.IGNORECASE)


def shortlist(query, hits, tokenizer, fingerprint, *, corpus_id=None):
    # Overlap does not create duplicate candidates or count terms twice.
    rows = {}
    wanted = informative(scoped_query(query, corpus_id), tokenizer)
    for hit in hits:
        chunks = hit["excerpt"].split("\n")
        if len(chunks) != hit["line_end"] - hit["line_start"] + 1:
            raise ValueError("compact_raw_hit_physical_line_mismatch")
        for off, line in enumerate(chunks):
            physical = hit["line_start"] + off
            key = (hit["file"], physical)
            if key in rows:
                previous, previous_hit = rows[key]
                if previous != line or previous_hit["source_sha256"] != hit["source_sha256"]:
                    raise ValueError("compact_raw_hit_overlap_disagreement")
            elif eligible(line, physical):
                rows[key] = (line, hit)

    terms_by_line = {key: informative(line, tokenizer) for key, (line, _) in rows.items()}
    pf = Counter(term for found in terms_by_line.values() for term in (found & wanted))
    weight = {term: 1.0 + math.log1p((len(rows) - count + 0.5) / (count + 0.5))
              for term, count in pf.items()}
    remains = set(wanted)
    chosen = []
    for n in range(1, MAX_LINES + 1):
        scored = []
        for key, found in terms_by_line.items():
            new = found & remains
            if not new:
                continue
            gain = math.fsum(weight[w] for w in sorted(new))
            local = found & wanted
            score = math.fsum(weight[w] for w in sorted(local))
            line, hit = rows[key]
            scored.append((-gain, -score, hit["rank"], key, line, hit, local))
        if not scored:
            break
        _, _, _, key, line, original, local = min(scored, key=lambda x: x[:4])
        terms_by_line.pop(key)
        remains -= local
        file, physical = key
        chosen.append({
            "rank": n, "raw_hit_rank": original["rank"], "file": file,
            "line_start": physical, "line_end": physical,
            "excerpt": line, "excerpt_sha256": fingerprint(line),
            "source_sha256": original["source_sha256"], "chunk_id": original["chunk_id"],
            "raw_window_sha256": original["excerpt_sha256"],
            "matched_informative_terms": sorted(local),
        })
    return chosen
