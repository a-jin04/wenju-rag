"""Import one user-selected local Markdown file and read literal excerpts.

No network, key source, model adapter, implicit discovery, PDF or browser.
The imported library keeps an immutable source copy in its own directory.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ask import reading_packet
from wenju import Rejected, count_index, data_home, digest, import_snapshot, load_profile, need, plain, tokens

MAX_SOURCE_BYTES = 1_000_000
LIB_PARTS = {"profile.json", "ready.json", "source", "index"}
NODE_NAME = "document.md"
MODE = "local_markdown_snapshot_only"


def canonical(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def windows_drive_type(root: str) -> int:
    # Volume classification only; never open a candidate UNC/user path here.
    from ctypes import WinDLL, c_uint, c_wchar_p
    fn = WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    fn.argtypes = [c_wchar_p]
    fn.restype = c_uint
    return int(fn(root))


def reject_redirected_node(st):
    need(not stat.S_ISLNK(st.st_mode) and not (getattr(st, "st_file_attributes", 0) & 1024),
         "windows_reparse_or_symbolic_path_refused")


def fixed_windows_path(path: Path, *, last_may_be_missing: bool = False) -> Path:
    p = path.absolute()
    drive = p.drive
    need(os.name == "nt" and len(drive) == 2 and drive[0].isascii() and drive[0].isalpha() and drive[1] == ":"
         and p.is_absolute() and ".." not in p.parts, "ordinary_fixed_windows_path_required")
    need(windows_drive_type(p.anchor) == 3, "nonfixed_windows_drive_refused")
    # Check ancestors shallow-to-deep, before resolve() or opening the leaf;
    # a journal/user path must not transparently traverse a junction or cloud link.
    for parent in reversed(p.parents):
        reject_redirected_node(parent.lstat())
    try:
        leaf = p.lstat()
    except FileNotFoundError:
        if last_may_be_missing:
            return p
        raise
    reject_redirected_node(leaf)
    return p


def read_markdown(file: Path) -> tuple[Path, bytes]:
    need(file.suffix.casefold() == ".md", "only_explicit_local_markdown_files_are_supported")
    p = plain(fixed_windows_path(file))
    need(p.is_file() and 0 < p.stat().st_size <= MAX_SOURCE_BYTES, "markdown_missing_or_outside_local_size_limit")
    need(0 < len(p.name) <= 220 and not any(ord(c) < 32 or ord(c) == 127 or c in "/\\:" for c in p.name),
         "source_display_name_is_not_a_plain_filename")
    with p.open("rb") as handle:
        raw = handle.read(MAX_SOURCE_BYTES + 1)
    need(0 < len(raw) <= MAX_SOURCE_BYTES, "markdown_size_limit_exceeded")
    decoded = raw.decode("utf-8-sig")
    need("\0" not in decoded and bool(tokens(decoded)), "empty_binary_or_not_indexable_in_current_lexical_version")
    return p, raw


def create_only(path: Path, content: bytes):
    with fixed_windows_path(path, last_may_be_missing=True).open("xb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


def manifest_for(display: str, content_sha: str) -> dict:
    return {"schema_version": 2, "corpus_id": "local-md-" + content_sha[:24],
            "content_sha256": content_sha, "files": {NODE_NAME: content_sha},
            "origin": {"kind": "operator_selected_local_file", "original_name": display,
                       "external_transfer_authorized": False}}


def opened(home_arg: Path):
    home = data_home(fixed_windows_path(home_arg))
    need(home.is_dir() and {p.name for p in home.iterdir()} == LIB_PARTS, "not_a_completed_local_markdown_library")
    source = plain(fixed_windows_path(home / "source"))
    index = plain(fixed_windows_path(home / "index"))
    m = plain(fixed_windows_path(home / "profile.json"))
    ready = plain(fixed_windows_path(home / "ready.json"))
    fixed_windows_path(index / "wenju-lite-v1.sqlite3")
    need(source.is_dir() and index.is_dir() and {p.name for p in source.iterdir()} == {NODE_NAME}
         and m.is_file() and ready.is_file() and 0 < ready.stat().st_size <= 8192, "local_markdown_library_layout_mismatch")
    try:
        receipt = json.loads(ready.read_bytes().decode("utf-8"))
    except (ValueError, RecursionError):
        raise Rejected("invalid_local_ready_record") from None
    profile = load_profile(m)
    _, source_copy = read_markdown(source / NODE_NAME)
    snapshot = digest(source_copy)
    need(profile.provenance_kind == "operator_selected_local_file"
         and type(receipt) is dict and receipt.get("library_mode") == MODE
         and receipt.get("source_sha256") == snapshot
         and receipt.get("source_url") is None
         and receipt.get("profile_sha256") == profile.profile_sha256
         and receipt.get("external_transfer_authorized") is False,
         "local_readiness_or_snapshot_changed")
    expected = manifest_for(receipt["original_file_name"], snapshot)
    need(m.read_bytes() == canonical(expected), "library_manifest_or_display_name_changed")
    return home, index, profile, receipt


def meta(receipt, profile):
    return {"library_mode": MODE, "source_display_name": receipt["original_file_name"],
            "source_sha256": receipt["source_sha256"], "corpus_id": profile.corpus_id,
            "source_attribution": "local_operator_selected_no_external_rights_inferred",
            "external_transfer_authorized": False, "model_requests": 0}


def import_file(file: Path, home_arg: Path):
    source, raw = read_markdown(file)
    sha = digest(raw)
    home = data_home(fixed_windows_path(home_arg, last_may_be_missing=True))
    if home.exists():
        _, index, profile, r = opened(home)
        need(r["source_sha256"] == sha, "different_source_requires_a_new_library_never_overwrites")
        check = count_index(index, profile)
        return {**meta(r, profile), "state": "already_indexed", "write_performed": False,
                "documents": check["documents"], "passages": check["passages"],
                "same_bytes_different_input_name": r["original_file_name"] != source.name}
    home.mkdir(exist_ok=False)
    source_home = home / "source"
    source_home.mkdir(exist_ok=False)
    manifest = home / "profile.json"
    create_only(source_home / NODE_NAME, raw)
    create_only(manifest, canonical(manifest_for(source.name, sha)))
    profile = load_profile(manifest)
    checked = import_snapshot(source_home, home / "index", profile)
    receipt = {"library_mode": MODE, "source_sha256": sha, "source_url": None,
               "original_file_name": source.name, "profile_sha256": profile.profile_sha256,
               "external_transfer_authorized": False, "initial_documents": checked["documents"],
               "initial_passages": checked["passages"], "source_bytes": len(raw)}
    # The last creation is the ready marker. Partial state is not offered as a
    # usable library and is never automatically erased or overwritten.
    create_only(home / "ready.json", canonical(receipt))
    return {**meta(receipt, profile), "state": "imported", "write_performed": True,
            "documents": checked["documents"], "passages": checked["passages"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    imp = sub.add_parser("import-file", help="Import one .md into a never-used or exactly matching library")
    imp.add_argument("--file", type=Path, required=True)
    status = sub.add_parser("status", help="Check a library's copied bytes and index")
    read = sub.add_parser("excerpts", help="Read exact lines; this does not generate an answer")
    read.add_argument("--query", required=True)
    read.add_argument("--format", choices=("json", "text"), default="json")
    for cmd in (imp, read, status):
        cmd.add_argument("--library", type=Path, required=True)
    a = p.parse_args()
    try:
        if a.action == "import-file":
            out = import_file(a.file, a.library)
        else:
            _, index, profile, receipt = opened(a.library)
            if a.action == "status":
                ready = count_index(index, profile)
                out = {**meta(receipt, profile), "state": ready["state"], "documents": ready["documents"],
                       "passages": ready["passages"], "profile_sha256": profile.profile_sha256}
            else:
                out = {**reading_packet(index, a.query, profile), **meta(receipt, profile)}
                if a.format == "text":
                    print(f'本机资料：{receipt["original_file_name"]}（原文摘录，未生成回答）')
                    print(out["text"].split("\n")[0])
                    for c in out["citations"]:
                        print(f'{c["label"]} {receipt["original_file_name"]}:{c["line_start"]} {c["excerpt"]}')
                    return 2 if out["state"] in ("execution_failed", "invalid_request") else 0
        print(json.dumps(out, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 2 if out["state"] in ("execution_failed", "invalid_request") else 0
    except Rejected as exc:
        print(json.dumps({"state": "refused", "reason": str(exc), "model_requests": 0,
                          "external_transfer_authorized": False}, ensure_ascii=False))
        return 2
    except (OSError, UnicodeError, sqlite3.Error, KeyError, TypeError) as exc:
        print(json.dumps({"state": "execution_failed", "reason": type(exc).__name__,
                          "model_requests": 0, "external_transfer_authorized": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
