"""Offline runtime constraints shared by the Windows loopback preview and its test."""
from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import platform
import selectors
import socket
import sys
import time

from local_manual import fixed_windows_path
from local_port_settings import DEFAULT_PORT, HOST, load_port_choice
from wenju import need

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
PORT_CHOICE = load_port_choice(ROOT)
# The fallback constant exists only for imports/exit. Invalid config is refused before bind.
PORT = PORT_CHOICE.port if PORT_CHOICE.port is not None else DEFAULT_PORT
ORIGIN = f"http://{HOST}:{PORT}"


class PreviewError(RuntimeError):
    """An expected preview boundary or setup refusal."""


def runtime_root(*, create=False) -> Path:
    """Inspect or create only this installation's own ordinary runs directory."""
    root = fixed_windows_path(RUNS, last_may_be_missing=True)
    if create and not root.exists():
        root.mkdir(exist_ok=True)
        # Recheck after mkdir, including when a second launcher got there first.
        root = fixed_windows_path(root)
    if root.exists():
        need(root.is_dir(), "preview_runs_not_a_directory")
    return root


def runtime_home(path: Path, *, create=False) -> Path:
    candidate = path.absolute()
    need(candidate.parent == RUNS and ".." not in candidate.parts and candidate.name not in {"", ".", ".."},
         "preview_run_must_be_direct_child_of_runs")
    root = runtime_root(create=create)
    checked = fixed_windows_path(root / candidate.name, last_may_be_missing=create)
    if create and not checked.exists():
        checked.mkdir(exist_ok=True)
        checked = fixed_windows_path(checked)
    need(checked.is_dir(), "preview_runtime_not_a_directory")
    return checked


def child(runtime: Path, name: str, *, fresh=False) -> Path:
    need(name.isascii() and name.replace("-", "").replace("_", "").isalnum(), "bad_preview_subfolder")
    checked = fixed_windows_path(runtime / name, last_may_be_missing=True)
    need(checked.parent == runtime, "preview_subfolder_outside_temp_run")
    if not checked.exists():
        checked.mkdir()
    elif fresh:
        raise PreviewError("preview control label already used; choose a new one after the previous process stops")
    need(checked.is_dir(), "preview_subfolder_not_a_directory")
    return checked


def _local_site(path: Path):
    need(path.is_absolute(), "pass_an_absolute_preinstalled_package_directory")
    out = fixed_windows_path(path)
    need(out.is_dir(), "preview_dependency_directory_is_missing")
    return out


def load_existing_packages(gradio_site: Path, pdf_site: Path):
    site, pdf = _local_site(gradio_site), _local_site(pdf_site)
    sys.path.append(str(site))
    for name in ("gradio", "uvicorn"):
        origin = importlib.util.find_spec(name)
        if origin is None or not origin.origin or Path(origin.origin) != site / name / "__init__.py":
            raise PreviewError(f"expected existing {name} in the explicitly selected package directory")
    os.environ["WENJU_PREVIEW_PDF_SITE"] = str(pdf)
    import gradio
    import uvicorn
    from pdf_text import candidate_pypdf
    library = candidate_pypdf()
    if (gradio.__version__, uvicorn.__version__, library.__version__) != ("6.34.0", "0.58.0", "7.4.2"):
        raise PreviewError("preview was validated only with Gradio 6.34.0, Uvicorn 0.58.0 and pypdf 7.4.2")
    return gradio, uvicorn, library


def offline_environment(private_root: Path, uploads: Path):
    env = {
        "GRADIO_ANALYTICS_ENABLED": "False",
        "GRADIO_TEMP_DIR": str(uploads),
        "GRADIO_EXAMPLES_CACHE": str(private_root / "gradio-examples"),
        "GRADIO_SERVER_NAME": HOST,
        "GRADIO_SERVER_PORT": str(PORT),
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
        "DO_NOT_TRACK": "1",
        "OTEL_SDK_DISABLED": "true",
        "HF_HOME": str(private_root / "hf-cache"),
        "HF_TOKEN_PATH": str(private_root / "no-token"),
        "XDG_CACHE_HOME": str(private_root / "cache"),
        "XDG_CONFIG_HOME": str(private_root / "no-config"),
        "APPDATA": str(private_root / "appdata"),
        "LOCALAPPDATA": str(private_root / "localappdata"),
        "HOME": str(private_root),
        "USERPROFILE": str(private_root),
        "TEMP": str(private_root),
        "TMP": str(private_root),
        "TMPDIR": str(private_root),
        "NO_PROXY": HOST,
    }
    # This affects only our process, never Windows or another user session.
    for k in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "GRADIO_API_KEY", "OPENAI_API_KEY",
              "OPENAI_BASE_URL", "DEEPSEEK_API_KEY", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
              "http_proxy", "https_proxy", "all_proxy", "GRADIO_ROOT_PATH"):
        try:
            del os.environ[k]  # Remove by name without materializing a value.
        except KeyError:
            pass
    os.environ.update(env)
    socket.gethostname = lambda: "wenju-loopback"
    v = sys.getwindowsversion()
    platform.win32_ver = lambda *args, **kw: (str(v.major), f"{v.major}.{v.minor}.{v.build}", "", "")


def restrict_preview(write_root: Path, role: str, *, allow_launcher=None):
    """Restrict ordinary Python networking/writes in this trusted test process.

    This is not an OS sandbox for arbitrary software. The listener itself uses
    an explicitly bound exclusive socket and the harness independently checks it.
    """
    def check_path(path):
        if isinstance(path, (str, bytes, os.PathLike)):
            target = Path(os.fsdecode(path)).absolute()
            if ".." in target.parts or not target.is_relative_to(write_root):
                raise PreviewError("blocked write outside this preview's private runtime")

    def guard(event, args):
        if event == "socket.__new__":
            if role == "dry":
                raise PreviewError("dry run forbids network sockets")
            if args[1] != socket.AF_INET or int(args[2]) != socket.SOCK_STREAM:
                raise PreviewError("preview requires IPv4 TCP only")
        if event == "socket.bind" and not (role == "server" and args[1] == (HOST, PORT)):
            raise PreviewError("blocked bind outside the one authorized loopback endpoint")
        if event == "socket.connect" and not (role == "client" and args[1] == (HOST, PORT)):
            raise PreviewError("blocked connection outside the authorized functional test")
        if event == "socket.getaddrinfo" and (role == "dry" or args[0] != HOST or args[1] not in (PORT, str(PORT))):
            raise PreviewError("blocked nonliteral network lookup")
        if event in {"socket.gethostbyaddr", "socket.gethostbyname", "socket.gethostbyname_ex",
                     "socket.getnameinfo", "socket.sendto", "socket.sendmsg"}:
            raise PreviewError("blocked unrelated network operation")
        if event == "subprocess.Popen" and (allow_launcher is None or not allow_launcher(args)):
            raise PreviewError("blocked unrelated process")
        if event in {"os.system", "os.startfile", "os.posix_spawn", "os.exec"}:
            raise PreviewError("unexpected preview process request")
        if event == "open":
            path, _, flags = args
            mask = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
            if flags is not None and flags & mask:
                check_path(path)
        if event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime"}:
            check_path(args[0])
        if event == "os.rename":
            check_path(args[0])
            check_path(args[1])

    sys.addaudithook(guard)


class _PollingSelector(selectors.SelectSelector):
    def select(self, timeout=None):
        wait = 0.02 if timeout is None else max(0.0, min(0.02, timeout))
        if not self.get_map():
            if wait:
                time.sleep(wait)
            return []
        return super().select(wait)


class PreviewLoop(asyncio.SelectorEventLoop):
    """Avoid the extra ephemeral TCP socketpair normally made on Windows."""

    def __init__(self):
        super().__init__(_PollingSelector())

    def _make_self_pipe(self):
        self._ssock = self._csock = None

    def _close_self_pipe(self):
        pass
