"""Wenju Lite preview: import one local Markdown file; prepare or replay a cited draft."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from answer import AdapterReply, HELP, MAX_RESPONSE_BYTES, canonical, read_strict_json, run_turn
from local_manual import NODE_NAME, fixed_windows_path, import_file, meta, opened, read_markdown
from wenju import Rejected, digest, need


def fixture_adapter(path, query, source_sha256):
    """Replay a separately supplied, source-bound script. It is not an answer algorithm."""
    path = fixed_windows_path(path)
    need(path.suffix.casefold() == ".json" and path.is_file(), "offline_fixture_requires_local_json_file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_RESPONSE_BYTES + 1)
    table = read_strict_json(raw.decode("utf-8"))
    need(type(table) is dict and set(table) == {"schema_version", "source_sha256", "cases"}
         and type(table["schema_version"]) is int and table["schema_version"] == 1
         and type(table["cases"]) is list and 1 <= len(table["cases"]) <= 12, "invalid_offline_fixture_shape")
    need(table["source_sha256"] == source_sha256, "offline_fixture_source_does_not_match")
    scripts = {}
    for case in table["cases"]:
        need(type(case) is dict and set(case) in ({"query", "reply"}, {"query", "fault"})
             and type(case["query"]) is str and 1 <= len(case["query"].strip()) <= 500
             and case["query"] not in scripts, "invalid_or_duplicate_offline_fixture_case")
        need(("reply" in case and type(case["reply"]) is dict) or case.get("fault") == "timeout",
             "invalid_offline_fixture_action")
        scripts[case["query"]] = case
    need(query in scripts, "offline_fixture_question_not_scripted")
    script = scripts[query]

    def replay(request):
        if script.get("fault") == "timeout":
            raise TimeoutError()
        return AdapterReply(request.turn_id, "stop", canonical(script["reply"]))

    return replay


def verify_snapshot_positions(home, refs, receipt):
    """Independently read the copied Markdown, not the SQLite window, before display."""
    _, raw = read_markdown(home / "source" / NODE_NAME)
    need(digest(raw) == receipt["source_sha256"], "copied_markdown_digest_changed")
    lines = raw.decode("utf-8").splitlines()  # Same physical-line convention as indexing.
    published = []
    for ref in refs:
        first, last, start = ref["line_start"], ref["line_end"], ref["column_start"]
        quote = ref["quote"]
        need(ref["file"] == NODE_NAME and ref["source_sha256"] == receipt["source_sha256"]
             and 1 <= first <= last <= len(lines) and 1 <= start <= len(lines[first - 1])
             and last - first == quote.count("\n"), "citation_locator_disagrees_with_copied_markdown")
        expected = "\n".join(lines[first - 1:last])
        need(expected[start - 1:start - 1 + len(quote)] == quote,
             "citation_text_disagrees_with_copied_markdown")
        published.append({**ref, "indexed_file": ref["file"], "file": receipt["original_file_name"]})
    return published


def error_result(state, reason, *, adapter_invocations=0):
    return {"state": state, "reason": reason,
            "text": HELP["execution_failed"] if state == "execution_failed" else "请求不适用；没有生成回答。",
            "claims": [], "citations": [], "audit": {"adapter_invocations": adapter_invocations,
                                                     "semantic_support_checked": False,
                                                     "copied_source_citations_verified": False}}


def ask_local(library, query, script):
    mode = "offline_scripted_fixture" if script is not None else "offline_prepare_only"
    base = {"mode": mode, "model_requests": 0, "external_transfer_authorized": False}
    try:
        home, index, profile, receipt = opened(library)
    except (Rejected, OSError, UnicodeError, sqlite3.Error, KeyError, TypeError):
        return {**base, **error_result("execution_failed", "local_markdown_library_unavailable")}
    base.update(meta(receipt, profile))
    try:
        adapter = fixture_adapter(script, query, receipt["source_sha256"]) if script is not None else None
    except Rejected as exc:
        # Application strings above are reason labels only, never include raw values.
        return {**base, **error_result("invalid_request", str(exc))}
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {**base, **error_result("invalid_request", "offline_fixture_unreadable_or_invalid_json")}

    result = run_turn(index, query, adapter, profile=profile)
    result["audit"]["copied_source_citations_verified"] = False
    if result["state"] == "cited_draft":
        try:
            result["citations"] = verify_snapshot_positions(home, result["citations"], receipt)
        except (Rejected, OSError, UnicodeError, KeyError, TypeError):
            # Do not echo a draft or response fingerprint after a release check fails.
            return {**base, **error_result("execution_failed", "copied_markdown_citation_check_failed",
                                           adapter_invocations=result["audit"]["adapter_invocations"])}
        result["audit"]["copied_source_citations_verified"] = True
    return {**result, **base}


def render_text(result):
    scripted = result["mode"] == "offline_scripted_fixture"
    print("无 Key 脚本替身（不是模型回答）" if scripted else "离线检索准备（未生成回答）")
    print(result["text"])
    reason = f' · {result["reason"]}' if result["reason"] else ""
    print(f'状态：{result["state"]}{reason}')
    for ref in result["citations"]:
        first, last = ref["line_start"], ref["line_end"]
        lines = str(first) if first == last else f"{first}–{last}"
        print(f'\n{ref["label"]} {ref["file"]}:{lines}\n{ref["quote"]}')
    if result["audit"]["copied_source_citations_verified"]:
        print("\n已与冻结 Markdown 逐字读回；不代表语义已核。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser("import-file", help="Import one explicit Markdown file to an isolated local library")
    imp.add_argument("--file", required=True, type=Path)
    ask = commands.add_parser("ask", help="Prepare retrieval or replay an explicitly selected offline script")
    ask.add_argument("--query", required=True)
    ask.add_argument("--offline-fixture", type=Path, help="Replay this source-bound JSON script; no model or network")
    ask.add_argument("--format", choices=("json", "text"), default="json")
    for command in (imp, ask):
        command.add_argument("--library", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "import-file":
        try:
            result = import_file(args.file, args.library)
        except Rejected as exc:
            result = {"state": "refused", "reason": str(exc), "model_requests": 0, "external_transfer_authorized": False}
        except (OSError, UnicodeError, sqlite3.Error, KeyError, TypeError) as exc:
            result = {"state": "execution_failed", "reason": type(exc).__name__, "model_requests": 0,
                      "external_transfer_authorized": False}
    else:
        result = ask_local(args.library, args.query, args.offline_fixture)
        if args.format == "text":
            render_text(result)
    if args.command == "import-file" or args.format == "json":
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 2 if result["state"] in {"refused", "execution_failed", "invalid_request", "response_rejected"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
