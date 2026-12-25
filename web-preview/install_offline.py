"""Install only the explicitly selected local wheels into this candidate's own venv."""
from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.metadata as md
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import site
import struct
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
SITE = VENV / "Lib" / "site-packages"
PDF = ROOT / "_deps" / "pdf"
PDF_NAME = "pypdf-7.4.2-py3-none-any.whl"
PDF_HASH = "50c057d2928b337757944aff50d9da4f72666381f9f94f3684f490f1380bd3f7"
UI_LOCK = ROOT / "requirements-ui.sha256.txt"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def key(name):
    return re.sub(r"[-_.]+", "-", name.lower())


def digest(f):
    with f.open("rb") as stream:
        return __import__("hashlib").file_digest(stream, "sha256").hexdigest()


def ensure_inside(path, *, fd_ok=False):
    if isinstance(path, int) and fd_ok:
        return
    require(isinstance(path, (str, bytes, os.PathLike)), "Unsupported writable path")
    p = Path(os.fsdecode(path)).resolve()
    if not p.is_relative_to(ROOT):
        raise PermissionError("Offline installer blocks all writes outside the candidate.")


def audit(event, args):
    if event.startswith("socket.") or event in {
        "os.system", "os.startfile", "os.startfile/2", "os.exec", "os.spawn",
        "subprocess.Popen", "os.posix_spawn", "os.symlink", "os.link",
    }:
        raise PermissionError("Offline installer blocks network access and child processes.")
    if event == "open":
        path, _, flags = args
        if flags is not None and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            ensure_inside(path, fd_ok=True)
    elif event in {"os.mkdir", "os.rmdir", "os.remove", "os.chmod", "os.utime", "os.truncate"}:
        ensure_inside(args[0])
    elif event == "os.rename":
        ensure_inside(args[0])
        ensure_inside(args[1])


def local_environment():
    require(sys.platform == "win32" and sys.version_info[:2] == (3, 11) and struct.calcsize("P") == 8,
            "Requires Windows x64 / CPython 3.11.")
    require(Path(sys.prefix).resolve() == VENV.resolve() and Path(sys.base_prefix).resolve() != VENV.resolve(),
            "Run this with the newly created .venv interpreter (no -S).")
    require(sys.flags.isolated and not site.ENABLE_USER_SITE, "Use python -I -B; user-site imports are not allowed.")
    require(re.search(r"(?im)^include-system-site-packages\s*=\s*false\s*$",
                      (VENV / "pyvenv.cfg").read_text(encoding="utf-8")),
            "The venv must not inherit global packages.")
    require(not any("site-packages" in Path(p).parts and not Path(p).resolve().is_relative_to(VENV.resolve())
                    for p in sys.path if p), "A foreign site-packages path is configured.")
    for name in tuple(os.environ):
        if name.upper().startswith("PIP_"):
            del os.environ[name]
    os.environ["PIP_CONFIG_FILE"] = os.devnull


def install_args(wheels):
    return ["install", "--no-index", "--no-cache-dir", "--only-binary=:all:", "--no-compile",
            "--find-links", str(wheels), "--no-input"]


def lock_rows():
    pinned = {}
    for row in UI_LOCK.read_text(encoding="utf-8").splitlines():
        if not row or row.startswith("#"):
            continue
        m = re.fullmatch(r"([a-z0-9-]+)==([a-zA-Z0-9.+!-]+) --hash=sha256:([0-9a-f]{64})", row)
        require(m and m[1] not in pinned, "Unexpected or duplicate wheel lock entry.")
        pinned[m[1]] = (m[2], m[3])
    require(len(pinned) == 53, "Expected exactly 53 fixed UI requirement hashes.")
    return pinned


def commands(mode, wheels):
    if mode == "bootstrap":
        import ensurepip
        bundled = Path(ensurepip.__file__).resolve().parent / "_bundled"
        bundled_pip = bundled / "pip-22.3.1-py3-none-any.whl"
        require(bundled_pip.is_file() and (bundled / "setuptools-65.5.0-py3-none-any.whl").is_file(),
                "The CPython 3.11.1 offline bootstrap wheels are absent.")
        require(not any(SITE.iterdir()), "Bootstrap requires an empty local environment.")
        sys.path.insert(0, str(bundled_pip))
        return install_args(bundled) + ["--no-deps", "pip==22.3.1", "setuptools==65.5.0"]
    if mode == "ui":
        pin = lock_rows()
        received = {}
        for wheel in wheels.glob("*.whl"):
            fields = wheel.stem.split("-")
            if len(fields) == 5 and key(fields[0]) in pin:
                k = key(fields[0])
                require(k not in received, "Ambiguous wheelhouse entry for a locked package.")
                received[k] = (fields[1], digest(wheel))
        require(received == pin, "A required local wheel is absent or differs from its locked hash.")
        return install_args(wheels) + ["--require-hashes", "-r", str(UI_LOCK)]
    if mode == "pdf":
        wheel = wheels / PDF_NAME
        require(wheel.is_file() and wheel.stat().st_size == 441183 and digest(wheel) == PDF_HASH,
                "The exact pypdf 7.4.2 wheel is absent or failed the approved digest.")
        require(not PDF.exists(), "The PDF install directory already exists. Refusing to overwrite.")
        PDF.parent.mkdir(exist_ok=True)
        return install_args(wheels) + ["--no-deps", "--require-hashes", "--target", str(PDF),
                                       "-r", str(ROOT / "requirements-pdf.lock")]
    require(mode == "check", "Unknown offline action.")
    if PDF.is_dir():
        sys.path.append(str(PDF))
    return ["check"]


def provenance():
    ui = {key(d.metadata["Name"]): d.version for d in md.distributions(path=[str(SITE)])}
    target = {k:v for k,(v,_) in lock_rows().items()}
    target.update(pip="22.3.1", setuptools="65.5.0")
    require(ui == target, "The venv does not contain exactly the locked local packages plus bundled bootstrap tools.")
    found = {key(d.metadata["Name"]):d.version for d in md.distributions(path=[str(PDF)])}
    require(found == {"pypdf": "7.4.2"}, "The candidate PDF dependency is not the expected isolated wheel.")
    sys.path.append(str(PDF))
    origins = {}
    for name, directory in (("gradio",SITE), ("uvicorn",SITE), ("pypdf",PDF)):
        spec = importlib.util.find_spec(name)
        p = Path(spec.origin).resolve() if spec and spec.origin else None
        require(p and p.is_relative_to(directory.resolve()), "An import resolved outside the new candidate.")
        origins[name] = p.relative_to(ROOT).as_posix()
    print(json.dumps({"python": ".".join(map(str,sys.version_info[:3])), "venv_isolated": True,
                      "global_site_packages": False, "locked_ui_distributions": len(ui)-2,
                      "bootstrap_tools": {"pip": ui["pip"],"setuptools":ui["setuptools"]},
                      "pdf_distributions": found, "origins": origins}, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("bootstrap","ui","pdf","check","provenance"))
    p.add_argument("wheelhouse", nargs="?", type=Path)
    arg = p.parse_args()
    if arg.mode in {"ui","pdf"}:
        require(arg.wheelhouse and arg.wheelhouse.is_dir(), "Select the explicit existing wheel directory.")
    local_environment()
    sys.addaudithook(audit)
    if arg.mode == "provenance":
        return provenance()
    (ROOT / "runs").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / "runs",prefix="pip-") as tmp:
        for name in ("TMP","TEMP","TMPDIR"):
            os.environ[name] = tmp
        sys.argv = ["pip","--isolated","--disable-pip-version-check", *commands(arg.mode,arg.wheelhouse)]
        return runpy.run_module("pip",run_name="__main__",alter_sys=True)


if __name__ == "__main__":
    main()
