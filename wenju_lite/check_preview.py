"""Run the offline preview end to end from a fresh Windows directory."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from local_manual import fixed_windows_path

GOOD = "How long do I hold the blue button to pair the Brooklamp S1 dial?"
MISSING = "Can the Brooklamp S1 dial pair with two lamps at the same time?"
TIMEOUT = "How do I check the Brooklamp S1 battery level?"
QUOTE = "Hold the blue button for 4 seconds, until the status light pulses twice."


def require(flag, message):
    if not flag:
        raise RuntimeError(message)


def check(fresh):
    fresh = fixed_windows_path(fresh, last_may_be_missing=True)
    fresh.mkdir(exist_ok=False)
    library = fresh / "demo-library"
    fixture = HERE / "examples" / "brooklamp-demo.json"
    source = HERE / "examples" / "brooklamp-s1.md"
    app = (sys.executable, "-I", "-B", "-S", "-X", "utf8", str(HERE / "wenju_preview.py"))
    # Child has no inherited provider variables, PATH, HOME, or configuration switches.
    system_root = os.environ.get("SystemRoot")
    require(bool(system_root), "Windows system root not present")
    child_env = {"SystemRoot": system_root, "TEMP": str(fresh), "TMP": str(fresh)}
    actual = []

    def cli(case, expected_exit, expected_state, *args, text=False):
        child = subprocess.run([*app, *map(str, args)], cwd=fresh, env=child_env,
                               capture_output=True, encoding="utf-8", timeout=30, check=False)
        require(child.returncode == expected_exit and not child.stderr, f"{case}: unexpected exit/stderr")
        if text:
            result = child.stdout
            require(expected_state in result, f"{case}: missing text marker")
        else:
            result = json.loads(child.stdout)
            require(result["state"] == expected_state and result["model_requests"] == 0
                    and result["external_transfer_authorized"] is False, f"{case}: state or boundary mismatch")
        actual.append({"case": case, "args": [str(a) if not isinstance(a, Path) else a.name for a in args],
                       "returncode": child.returncode, "stdout": result})
        return result

    def ask(case, expected_exit, state, query, scripted=False, text=False):
        mode = ["--offline-fixture", fixture] if scripted else []
        fmt = ["--format", "text"] if text else []
        return cli(case, expected_exit, state, "ask", "--library", library, "--query", query, *mode, *fmt, text=text)

    imported = cli("first_import", 0, "imported", "import-file", "--file", source, "--library", library)
    copy = library / "source" / "document.md"
    require(imported["documents"] == 1 and imported["passages"] == 2 and copy.read_bytes() == source.read_bytes(),
            "sample snapshot mismatch")
    repeated = cli("same_bytes_again", 0, "already_indexed", "import-file", "--file", source, "--library", library)
    require(repeated["write_performed"] is False, "second import wrote data")
    draft = ask("supported_scripted", 0, "cited_draft", GOOD, scripted=True)
    require(len(draft["claims"]) == len(draft["citations"]) == 1, "missing cited draft")
    ref = draft["citations"][0]
    require(ref["file"] == source.name and ref["line_start"] == ref["line_end"] == 14
            and ref["quote"] == copy.read_text(encoding="utf-8").splitlines()[13] == QUOTE
            and draft["audit"]["copied_source_citations_verified"] is True
            and draft["audit"]["semantic_support_checked"] is False and draft["audit"]["adapter_invocations"] == 1,
            "literal quote/provenance or audit mismatch")
    negative = ask("insufficient_after_retrieval", 0, "insufficient_evidence", MISSING, scripted=True)
    require(negative["audit"]["raw_hit_count"] >= 1 and negative["audit"]["adapter_invocations"] == 1
            and not negative["claims"] and not negative["citations"], "insufficiency was not a scripted reply over hits")
    timeout = ask("adapter_timeout", 2, "execution_failed", TIMEOUT, scripted=True)
    require(timeout["reason"] == "adapter_timeout" and timeout["audit"]["adapter_invocations"] == 1
            and not timeout["citations"], "timeout not reported as failure")
    nohit = ask("no_retrieval_hit", 0, "no_retrieved_evidence", "quasar magnetosphere")
    require(nohit["audit"]["adapter_invocations"] == nohit["audit"]["raw_hit_count"] == 0, "no-hit path invoked adapter")
    prepare = ask("normal_question_without_fixture", 0, "prepared_only", GOOD)
    require(prepare["audit"]["adapter_invocations"] == 0 and not prepare["claims"], "default ask invented a reply")
    shown = ask("reader_text", 0, "brooklamp-s1.md:14", GOOD, scripted=True, text=True)
    require(QUOTE in shown and "cited_draft" in shown, "reader lost provenance")
    record = {"scope": "fresh local preview directory, real SQLite, scripted answers only",
              "python_version": sys.version.split()[0], "model_requests": 0, "child_inherited_provider_env": False,
              "passed": len(actual), "actual": actual}
    with (fresh / "cli-acceptance.json").open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(record, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True, help="A new, absent directory on a fixed Windows drive")
    args = parser.parse_args()
    try:
        record = check(args.run_dir)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Preview check failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(f'Passed {record["passed"]} CLI invocations; scripted only; see cli-acceptance.json in the run directory.')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
