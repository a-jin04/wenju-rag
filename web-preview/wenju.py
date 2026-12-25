"""Standalone pinned Markdown corpus import and lexical retrieval (Python stdlib only)."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata

SNAPSHOT = "c894c553dbbc6ecc25843d9ea8159a1e826f01d3"
SCOPE_SHA = "ceff1fff664f4ef53042c02184c4ba9438afdef9f6c3e5614ca9f2ab2ff44a8c"
PINS = {
    "async.md": "b0722b05e5b8aad6b2518fda345907092a5d4f11c337d50242f7a0a03e739e5b",
    "clients.md": "fdbd23682e9e97b4b7362a45ce6e452980ccd529940ee3f8766f2b81858371d0",
    "environment_variables.md": "1eba9a41026ed8058802f50b4036685c205717690fcdc8b9588698671fafedaa",
    "exceptions.md": "5e59ac5575373f359c45b8685cfb5813ba8d3a834052c7c0427789b32722324f",
    "logging.md": "45fa8302ac520253fd178e45d266c5e8557adce887b39ddb3aefb2ec6ef365a9",
    "proxies.md": "38f3be3b3babe015f9b9878c8ed207144e860a572b5c1dbf8eb7924d4a738960",
    "quickstart.md": "c911c7def119041a4ad2b436548eacc00a825ee5cb5c234b85a8e04c8da64811",
    "resource-limits.md": "48463dfbcc09e28b174cf07695a937119da537436dc534421b64dcca7a024559",
    "ssl.md": "be16dfabdcdb5b1bd1081cf3302d232a22dc71065785d146ea202ac4a8fac591",
    "timeouts.md": "48959a587ecc6430f9051ab1b1c76fcebc3f3e95ec01199281aab813a2dcfaa1",
    "transports.md": "55648dd15c551f151f538aa79c8d2934bb581528d85bcc0fe3d810ac4a5ca382",
    "troubleshooting.md": "3a9f68c58a03575ac88ce94da22d2f7c93d2e88df54e7f9be1061ca6fafd3c96"
}
DB_NAME = "wenju-lite-trial-v2.sqlite3"
APP_ID = 0x574A4C32
SCHEMA_VERSION = 2
WINDOW, STRIDE, LIMIT = 24, 16, 5
TOKEN = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*")
META = {"corpus_commit": SNAPSHOT, "scope_sha256": SCOPE_SHA, "retriever": "literal_bm25_latin_han2_lines24_stride16_v2"}


@dataclass(frozen=True)
class CorpusProfile:
    corpus_id: str
    revision: str
    profile_sha256: str
    file_pins: tuple[tuple[str, str], ...]
    legacy_httpx: bool = False
    provenance_kind: str = "pinned_reference"

    @property
    def pins(self) -> dict[str, str]:
        return dict(self.file_pins)

    @property
    def metadata(self) -> dict[str, str]:
        meta = {"corpus_commit": self.revision, "scope_sha256": self.profile_sha256, "retriever": META["retriever"]}
        if not self.legacy_httpx:
            meta["corpus_id"] = self.corpus_id
        if self.provenance_kind == "operator_selected_local_file":
            meta["revision_kind"] = "content_sha256_not_git"
            meta["external_boundary"] = "local_only"
        return meta


HTTPX_PROFILE = CorpusProfile("httpx", SNAPSHOT, SCOPE_SHA, tuple(sorted(PINS.items())), legacy_httpx=True)
SCHEMA = """
CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE documents (
    name TEXT PRIMARY KEY, digest TEXT NOT NULL, line_count INTEGER NOT NULL CHECK(line_count>0)
);
CREATE TABLE passages (
    id TEXT PRIMARY KEY, filename TEXT NOT NULL REFERENCES documents(name),
    first_line INTEGER NOT NULL, last_line INTEGER NOT NULL, body TEXT NOT NULL,
    digest TEXT NOT NULL, token_count INTEGER NOT NULL CHECK(token_count>0),
    UNIQUE(filename, first_line)
);
CREATE TABLE postings (
    term TEXT NOT NULL, passage_id TEXT NOT NULL REFERENCES passages(id), frequency INTEGER NOT NULL CHECK(frequency>0),
    PRIMARY KEY(term, passage_id)
);
"""


class Rejected(ValueError):
    """Input or store could not be accepted without changing scope."""


def need(ok, issue):
    if not ok:
        raise Rejected(issue)


def digest(text: str | bytes) -> str:
    return sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def is_alias(path: Path) -> bool:
    stat = path.lstat()
    return path.is_symlink() or bool(getattr(stat, "st_file_attributes", 0) & 1024)


def plain(path: Path) -> Path:
    absolute = path.absolute()
    need(absolute.resolve(strict=True) == absolute and not is_alias(absolute), "path_redirection_refused")
    return absolute


def load_profile(manifest: Path | None = None) -> CorpusProfile:
    """Read only an explicitly selected local manifest. Provenance is data, never a URL to fetch."""
    if manifest is None:
        return HTTPX_PROFILE
    p = plain(manifest)
    need(p.is_file() and 0 < p.stat().st_size <= 16_384, "invalid_local_profile_file")
    raw = p.read_bytes()

    def fields(pairs):
        out = {}
        for k, v in pairs:
            need(k not in out, "duplicate_profile_key")
            out[k] = v
        return out

    try:
        values = json.loads(raw.decode("utf-8"), object_pairs_hook=fields)
    except Rejected:
        raise
    except (ValueError, RecursionError):
        raise Rejected("invalid_profile_json") from None
    if type(values) is dict and type(values.get("schema_version")) is int and values["schema_version"] == 2:
        return load_local_snapshot_profile(values, raw)
    info = {"title", "publisher", "source_url", "license_id", "license_url", "license_source_url"}
    need(type(values) is dict and set(values) == {"schema_version", "corpus_id", "revision", "files"} | info
         and type(values["schema_version"]) is int and values["schema_version"] == 1,
         "unsupported_profile_schema")
    need(all(isinstance(values[field], str) and 1 <= len(values[field]) <= 500
             and all(ord(ch) >= 32 for ch in values[field]) for field in info),
         "profile_needs_bounded_provenance_and_license")
    need(all(values[field].startswith("https://") for field in ("source_url", "license_url", "license_source_url")),
         "profile_source_and_license_must_be_https_references")
    name, rev, files = values["corpus_id"], values["revision"], values["files"]
    need(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{1,63}", name) is not None
         and name != "httpx" and isinstance(rev, str) and re.fullmatch("[0-9a-f]{40}", rev) is not None,
         "invalid_profile_identity_or_reserved_httpx_profile")
    need(type(files) is dict and 1 <= len(files) <= 24
         and len({f.casefold() for f in files}) == len(files) and all(
             re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}[.]md", f) is not None
             and isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s) is not None for f, s in files.items()),
         "invalid_profile_file_pins")
    return CorpusProfile(name, rev, digest(raw), tuple(sorted(files.items())))


def load_local_snapshot_profile(values, raw) -> CorpusProfile:
    need(set(values) == {"schema_version", "corpus_id", "content_sha256", "files", "origin"},
         "invalid_local_only_profile_schema")
    source, files, origin = values["content_sha256"], values["files"], values["origin"]
    need(isinstance(source, str) and re.fullmatch("[0-9a-f]{64}", source) is not None
         and values["corpus_id"] == "local-md-" + source[:24] and files == {"document.md": source},
         "local_profile_is_not_anchored_to_exact_source_bytes")
    need(type(origin) is dict and set(origin) == {"kind", "original_name", "external_transfer_authorized"}
         and origin["kind"] == "operator_selected_local_file" and origin["external_transfer_authorized"] is False,
         "local_file_profile_cannot_grant_external_transfer")
    name = origin["original_name"]
    need(isinstance(name, str) and 0 < len(name) <= 220 and name.lower().endswith(".md")
         and not any(ord(c) < 32 or ord(c) == 127 or c in "/:" or ord(c) == 92 for c in name),
         "invalid_local_source_display_name")
    return CorpusProfile(values["corpus_id"], "sha256:" + source, digest(raw), tuple(files.items()),
                         provenance_kind="operator_selected_local_file")


def snapshot_files(corpus: Path, profile: CorpusProfile = HTTPX_PROFILE) -> tuple[Path, dict[str, list[str]]]:
    corpus = plain(corpus)
    need(corpus.is_dir() and {p.name for p in corpus.iterdir()} == set(profile.pins),
         "corpus_must_be_the_exact_frozen_httpx_directory" if profile.legacy_httpx else "corpus_files_do_not_match_profile")
    docs = {}
    source_bytes = 0
    for name, pin in profile.file_pins:
        path = plain(corpus / name)
        need(path.parent == corpus and path.is_file(), "corpus_member_is_not_a_plain_file")
        size = path.stat().st_size
        source_bytes += size
        need(0 < size <= 1_000_000 and source_bytes <= 4_000_000, "this_local_markdown_profile_exceeds_source_budget")
        raw = path.read_bytes()
        need(len(raw) == size and digest(raw) == pin,
             ("frozen_httpx_corpus_member_changed:" if profile.legacy_httpx else "pinned_corpus_member_changed:") + name)
        lines = raw.decode("utf-8").splitlines()
        need(bool(lines), "empty_source_document")
        docs[name] = lines
    return corpus, docs


HAN = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\U00020000-\U0002FA1F]+")
QUESTION_FILLER = frozenset("请问 什么 怎么 如何 可以 是否 哪些 哪个 多少 多久 怎样 这里 一下 能否".split())


def tokens(text: str) -> list[str]:
    """Keep the old Latin tokens; add only exact overlapping pairs of Han characters."""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    out = TOKEN.findall(normalized)
    for run in HAN.findall(normalized):
        if len(run) == 1:
            out.append("han1:" + run)
        else:
            out.extend("han2:" + run[i:i+2] for i in range(len(run) - 1))
    return out


def query_tokens(text: str) -> list[str]:
    return [term for term in tokens(text)
            if not term.startswith("han2:") or term[5:] not in QUESTION_FILLER]


def split(lines: list[str]):
    for start in range(0, len(lines), STRIDE):
        stop = min(start + WINDOW, len(lines))
        excerpt = "\n".join(lines[start:stop])
        counts = Counter(tokens(excerpt))
        if counts:
            yield start + 1, stop, excerpt, counts
        if stop == len(lines):
            return


def data_home(path: Path, source: Path | None = None) -> Path:
    absolute = path.absolute()
    parent = plain(absolute.parent)
    target = parent / absolute.name
    if source is not None:
        need(not (target.is_relative_to(source) or source.is_relative_to(target)),
             "data_directory_must_be_separate_from_source")
    if target.exists() or target.is_symlink():
        target = plain(target)
        need(target.is_dir(), "data_path_not_a_directory")
    return target


def connect_readonly(path: Path):
    con = sqlite3.connect(plain(path).as_uri() + "?mode=ro", uri=True)
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA trusted_schema = OFF")
    return con


def verified_status(con: sqlite3.Connection, profile: CorpusProfile = HTTPX_PROFILE) -> dict:
    need(con.execute("PRAGMA application_id").fetchone()[0] == APP_ID
         and con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION,
         "unrecognized_standalone_index")
    need(dict(con.execute("SELECT name, value FROM meta")) == profile.metadata, "index_snapshot_or_schema_mismatch")
    need(dict(con.execute("SELECT name, digest FROM documents")) == profile.pins, "indexed_documents_do_not_match_snapshot")
    docs = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    count = con.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    postings = con.execute("SELECT COUNT(*) FROM postings").fetchone()[0]
    need(docs == len(profile.file_pins) and count >= docs and postings >= count, "index_is_incomplete")
    result = {"documents": docs, "passages": count, "postings": postings, "scope_commit": profile.revision,
              "schema_version": SCHEMA_VERSION, "retriever": META["retriever"]}
    if not profile.legacy_httpx:
        result.update(corpus_id=profile.corpus_id, profile_sha256=profile.profile_sha256)
    if profile.provenance_kind == "operator_selected_local_file":
        result.update(scope_revision_kind="content_sha256_not_git", external_transfer_authorized=False)
    return result


def existing_database(home: Path) -> Path:
    need(home.is_dir(), "no_index_at_this_data_directory")
    need({p.name for p in home.iterdir()} == {DB_NAME}, "data_directory_is_not_a_complete_standalone_index")
    final = plain(home / DB_NAME)
    need(final.is_file(), "index_not_a_file")
    return final


def import_snapshot(corpus_arg: Path, home_arg: Path, profile: CorpusProfile = HTTPX_PROFILE) -> dict:
    corpus, docs = snapshot_files(corpus_arg, profile)
    home = data_home(home_arg, corpus)
    source_pins = profile.pins
    if home.exists():
        members = {p.name for p in home.iterdir()}
        if members == {DB_NAME}:
            with closing(connect_readonly(existing_database(home))) as con:
                return {"state": "already_indexed", "write_performed": False, **verified_status(con, profile)}
        need(not members, "refusing_to_write_nonempty_data_directory")
    else:
        home.mkdir()
    build = home / (DB_NAME + ".building")
    final = home / DB_NAME
    with build.open("xb"):
        pass
    staging_owned = True
    try:
        with closing(sqlite3.connect(str(build))) as con:
            con.execute("PRAGMA foreign_keys = ON")
            con.executescript(SCHEMA)
            with con:
                con.execute(f"PRAGMA application_id = {APP_ID}")
                con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                con.executemany("INSERT INTO meta (name, value) VALUES (?, ?)", sorted(profile.metadata.items()))
                for name, lines in sorted(docs.items()):
                    con.execute("INSERT INTO documents VALUES (?, ?, ?)", (name, source_pins[name], len(lines)))
                    for first, last, text, counts in split(lines):
                        content_hash = digest(text)
                        pid = digest(f"{profile.revision}/{name}:{first}-{last}:{content_hash}")
                        con.execute("INSERT INTO passages VALUES (?, ?, ?, ?, ?, ?, ?)",
                                    (pid, name, first, last, text, content_hash, sum(counts.values())))
                        con.executemany("INSERT INTO postings VALUES (?, ?, ?)",
                                        [(term, pid, freq) for term, freq in sorted(counts.items())])
                stats = verified_status(con, profile)
        need(not final.exists() and not final.is_symlink(), "destination_index_exists_no_replacement")
        if os.name == "nt":
            build.rename(final)  # Windows rename does not overwrite the target.
        else:
            os.link(build, final)  # Atomic no-overwrite publication on local disks.
            build.unlink()
        staging_owned = False
        return {"state": "imported", "write_performed": True, **stats}
    finally:
        # Remove only the exact, exclusively created staging file if not published.
        if staging_owned:
            build.unlink(missing_ok=True)


def count_index(home: Path, profile: CorpusProfile = HTTPX_PROFILE) -> dict:
    with closing(connect_readonly(existing_database(data_home(home)))) as con:
        return {"state": "index_ready", **verified_status(con, profile)}


def search(home: Path, query: str, profile: CorpusProfile = HTTPX_PROFILE) -> dict:
    need(1 <= len(query.strip()) <= 500, "query_must_be_nonempty_and_at_most_500_characters")
    terms = sorted(set(query_tokens(query)))
    need(len(terms) <= 64, "too_many_literal_query_terms")
    with closing(connect_readonly(existing_database(data_home(home)))) as con:
        stats = verified_status(con, profile)
        n, avg = con.execute("SELECT COUNT(*), AVG(token_count) FROM passages").fetchone()
        matches = []
        if terms:
            marks = ",".join("?" for _ in terms)
            matches = list(con.execute(
                "SELECT p.id,p.filename,p.first_line,p.last_line,p.body,p.digest,p.token_count,"
                "d.digest,t.term,t.frequency "
                "FROM postings t JOIN passages p ON p.id=t.passage_id "
                "JOIN documents d ON d.name=p.filename "
                f"WHERE t.term IN ({marks}) ORDER BY p.id,t.term", terms
            ))
    df = Counter(m[8] for m in matches)
    by_passage = defaultdict(list)
    for row in matches:
        by_passage[row[0]].append(row)
    scores = []
    for rows in by_passage.values():
        first = rows[0]
        normalizer = 1.2 * (0.25 + 0.75 * first[6] / avg)
        score = math.fsum(math.log1p((n-df[x[8]]+0.5)/(df[x[8]]+0.5)) * x[9]*2.2/(x[9]+normalizer) for x in rows)
        scores.append((score, first, [x[8] for x in rows]))
    scores.sort(key=lambda x: (-x[0], x[1][1], x[1][2], x[1][3]))
    hits = []
    for rank, (score, p, hit_terms) in enumerate(scores[:LIMIT], 1):
        pid, file, start, stop, excerpt, excerpt_hash, _, source_sha, *_ = p
        need(digest(excerpt) == excerpt_hash and digest(f"{profile.revision}/{file}:{start}-{stop}:{excerpt_hash}") == pid,
             "index_excerpt_fingerprint_changed")
        hits.append({"rank": rank, "score": format(score, ".12g"), "file": file, "line_start": start,
                     "line_end": stop, "excerpt": excerpt, "excerpt_sha256": excerpt_hash,
                     "chunk_id": pid, "source_sha256": source_sha, "matched_terms": hit_terms})
    return {"state": "retrieved" if hits else "no_literal_overlap", "query": query, "query_terms": terms,
            "retrieval_only": True, "model_requests": 0, "hits": hits, **stats}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    which = p.add_subparsers(dest="action", required=True)
    load = which.add_parser("import", help="Create or safely reopen an index of the frozen 12-file scope")
    load.add_argument("--corpus", type=Path, required=True)
    load.add_argument("--data-dir", type=Path, required=True)
    check = which.add_parser("status", help="Read the local index without writing or reading the corpus")
    check.add_argument("--data-dir", type=Path, required=True)
    ask = which.add_parser("search", help="Read-only retrieval of exact indexed source excerpts")
    ask.add_argument("--data-dir", type=Path, required=True)
    ask.add_argument("--query", required=True)
    for command in (load, check, ask):
        command.add_argument("--profile", type=Path, help="Local pinned Markdown corpus manifest; default is legacy HTTPX")
    opts = p.parse_args()
    try:
        profile = load_profile(opts.profile)
        result = (import_snapshot(opts.corpus, opts.data_dir, profile) if opts.action == "import"
                  else count_index(opts.data_dir, profile) if opts.action == "status"
                  else search(opts.data_dir, opts.query, profile))
    except Rejected as err:
        print(json.dumps({"state": "refused", "reason": str(err)}), file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, UnicodeError) as err:
        print(json.dumps({"state": "error", "reason": type(err).__name__}), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
