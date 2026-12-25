"""Smoke-test the actual local CLI against three synthetic formats, with no sockets."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
LOCAL = ROOT / ".venv"
FIXTURES = (
    ("examples/近义检索与场景-合成样例.docx", "等待五秒", "正文第 5 段", "无响应时等待五秒。"),
    ("examples/松桥设备手册-混合页-合成样例.pdf", "待机时无响应", "第 3 页", "待机时无响应，等待五秒。"),
    ("examples/WY-620 步骤卡-合成样例.md", "导纸挡板", "第 6 行", "将导纸挡板轻推到纸边。"),
)


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def snapshot():
    return {
        rel: (hashlib.sha256((ROOT / rel).read_bytes()).hexdigest(), (ROOT / rel).stat().st_mtime_ns)
        for rel, *_ in FIXTURES
    }


def invoke_cli(work, args):
    work = work.resolve(strict=True)
    require(work.parent == RUNS.resolve(), "CLI smoke work must be just beneath this candidate's runs.")
    require(work.name.startswith("smoke-"), "CLI smoke accepts only work created for this test.")

    # The shipped CLI creates its selected-upload scratch directory as a sibling
    # of the test profile. Allow only a fresh name that this process mkdirs.
    owned_scratch = set()
    local_runs = work.parent

    def audit(event, args):
        if event.startswith("socket.") or event in {
            "subprocess.Popen", "os.system", "os.startfile", "os.startfile/2",
            "os.symlink", "os.link", "urllib.Request", "http.client.connect",
        }:
            raise PermissionError("Smoke test blocks network, filesystem links, and child processes.")
        paths = ()
        if event == "open":
            path, _, flags = args
            if isinstance(path, (str, bytes, os.PathLike)) and flags is not None and (
                flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            ):
                paths = (path,)
        elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime", "os.truncate"}:
            paths = args[:1]
        elif event == "os.rename":
            paths = args[:2]
        for value in paths:
            p = Path(os.fsdecode(value)).resolve()
            if p.is_relative_to(work):
                continue
            if (event == "os.mkdir" and p.parent == local_runs and
                p.name.startswith("shelf-select-") and len(p.name) == len("shelf-select-") + 8 and
                p.name.removeprefix("shelf-select-").replace("_", "a").isalnum() and not p.exists()):
                owned_scratch.add(p)
            if not any(p.is_relative_to(folder) for folder in owned_scratch):
                raise AssertionError("Unexpected write outside this test's own profile and selected-upload scratch.")

    sys.addaudithook(audit)
    os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(work)
    sys.argv = [str(ROOT / "shelf_cli.py"), "--home", str(work / "p"), "--json", *args]
    runpy.run_path(str(ROOT / "shelf_cli.py"), run_name="__main__")


def main():
    before = snapshot()
    initial_runs = set(RUNS.iterdir())
    with TemporaryDirectory(dir=RUNS, prefix="smoke-") as test_dir:
        work = Path(test_dir).resolve()
        env = {k:v for k,v in os.environ.items()
               if not (k.upper().startswith(("WENJU_", "PIP_")) or k.upper() in
                       {"PYTHONHOME","PYTHONPATH","VIRTUAL_ENV"})}
        env["GRADIO_ANALYTICS_ENABLED"] = "False"
        count = 0

        def call(*args):
            nonlocal count
            cmd = [sys.executable,"-I","-B","-X","utf8",str(Path(__file__).resolve()),"--invoke-cli",str(work),*args]
            run = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
                                 errors="replace", timeout=35, creationflags=subprocess.CREATE_NO_WINDOW)
            data = json.loads(run.stdout) if run.stdout.strip() else {}
            require(run.returncode == 0, f"{args[0]} failed: {run.returncode}, {data.get('state')}, {run.stderr[-1600:]}")
            require(data.get("model_requests")==0 and data.get("sent_externally") is False,
                    "The CLI did not confirm the offline-only request.")
            count += 1
            return data

        identifiers = {}
        evidence = {}
        for rel, *_ in FIXTURES:
            add = call("add","--file",str(ROOT / rel))
            require(add["state"]=="added", f"Failed to add {rel}: {add['message']}")
            identifiers[rel] = add["item"]["id"]
        listed = call("list")
        require(len(listed["items"])==3 and {x["id"] for x in listed["items"]}==set(identifiers.values()),
                "A fresh CLI invocation did not reopen all three saved SQLite indexes.")
        for rel, question, locator, quote in FIXTURES:
            ident = identifiers[rel]
            data = call("search","--id",ident,"--query",question)
            match = next((x for x in data["citations"] if x["anchor"]==locator and quote in x["excerpt"]),None)
            require(data["state"]=="excerpts_available" and match and match["item"]["id"]==ident and
                    quote in match["context"], f"{rel} failed to return the expected original at {locator}: {[r['anchor'] for r in data['citations']]}")
            item = {"name": Path(rel).name, "query": question,"locator": match["anchor"],"excerpt": match["excerpt"]}
            if Path(rel).suffix == ".pdf":
                require(match["physical_page"]==3, "Source page shifted over the unindexed physical page.")
                require(any("第 2 页未提取到文字" in f["message"] for f in data["files"]),
                        "The unreadable second page was not disclosed.")
                item["omitted_physical_page"] = 2
            evidence[Path(rel).suffix.lstrip(".")] = item
        m = identifiers[FIXTURES[2][0]]
        question = "测试页怎么打？"
        suggestions = call("steps","--id",m,"--query",question)
        require(suggestions["state"]=="section_options" and not suggestions["citations"] and
                len(suggestions["section_options"])==1, "A new venv did not preserve explicit section selection.")
        selected = suggestions["section_options"][0]
        result = call("steps","--id",m,"--query",question,"--section",selected["choice"])
        order = [x.get("step") for x in result["citations"]]
        anchors = [x["anchor"] for x in result["citations"]]
        require(order==[1,2,3] and anchors==["第 5 行","第 6 行","第 7 行"] and
                all(x["item"]["id"]==m for x in result["citations"]),
                "Source attribution or original step order changed after explicit selection.")
    require(not work.exists() and set(RUNS.iterdir())==initial_runs and snapshot()==before, "Synthetic files changed or disposable smoke state remains.")
    print(json.dumps({"status":"verified","cli_invocations":count,"actual_sqlite_reopen":True,
                      "formats":evidence,"selected_section":{"title":selected["title"],"ordered_anchors":anchors},
                      "synthetic_original_bytes_and_mtimes_unchanged":True, "network":False,
                      "launched_service":False,"launched_browser":False},ensure_ascii=False))


if __name__ == "__main__":
    require(Path(sys.prefix).resolve()==LOCAL.resolve() and sys.flags.isolated,
            "Use this candidate's .venv Python with -I -B.")
    if sys.argv[1:2]==["--invoke-cli"]:
        invoke_cli(Path(sys.argv[2]),sys.argv[3:])
    else:
        main()
