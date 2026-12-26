"""Private Windows preview entry point. Nothing is launched without an explicit mode."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from local_manual import canonical, create_only, fixed_windows_path
from local_trial_policy import LocalOnlyDocuments
from qa_daily_bridge import DailyAnswerBridge
from loopback_diagnostics import emit_failure
from preview_support import (HOST, ORIGIN, PORT, PORT_CHOICE, PreviewError, PreviewLoop, child, load_existing_packages,
                             offline_environment, restrict_preview, runtime_home)
from shelf_backup import existing_restored
from shelf_page import make_shelf_page
from shelf_store import ShelfStore
from thin_reader import ERRORS


class PreviewHeaders:
    """Limit this app to same-machine traffic and forbid external page resources."""

    CSP = (b"default-src 'self'; connect-src 'self'; script-src 'self' 'unsafe-inline'; "
           b"style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; "
           b"worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")

    def __init__(self, app):
        self.inner = LocalOnlyDocuments(app, origin=ORIGIN)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            client = scope.get("client")
            if not client or client[0] != HOST:
                from starlette.responses import PlainTextResponse
                await PlainTextResponse("仅本机 IPv4 回环可访问。", status_code=403)(scope, receive, send)
                return

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                add = [
                    (b"content-security-policy", self.CSP),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                ]
                message["headers"] = [*message.get("headers", ()), *add]
            await send(message)

        await self.inner(scope, receive, guarded_send)


def app_graph(gr, store, upload_root, *, answer_exchange=None):
    from gradio.routes import App

    page = make_shelf_page(store, upload_root, gr, answer_exchange=answer_exchange)
    page.theme = gr.themes.Base(font=["system-ui", "sans-serif"], font_mono=["Consolas", "monospace"])
    # Match the pinned Gradio launcher's local theme setup, without reading optional
    # launch-time custom CSS/head paths or opening its network server.
    page.theme_css = page.theme._get_theme_css()
    page.stylesheets = list(page.theme._stylesheets)
    if page.stylesheets:
        raise PreviewError("the embedded browser theme must reference local styles only")
    page.theme_hash = hashlib.sha256(page.theme_css.encode("utf-8")).hexdigest()
    page.share = False
    page.local_url = ORIGIN + "/"
    page.queue(default_concurrency_limit=1, max_size=8)
    app = App.create_app(page, strict_cors=True, mcp_server=False)
    page.app = page.server_app = app
    page.has_launched = True   # We provide the listener, not Blocks.launch().
    page.config = page.get_config_file()
    return page, PreviewHeaders(app)


async def initialize_embedded_browser(page):
    """Run Gradio's pinned-version browser startup locally, without a self-HTTP request."""
    app = page.app
    if app.startup_events_triggered:
        return
    try:
        page.run_startup_events()
        await page.run_extra_startup_events()
    except BaseException:
        page._queue.close()
        raise
    app.startup_events_triggered = True



async def lifecycle(server, page, listener, control: Path, timeout: int, housekeeping=None):
    start = time.monotonic()
    ready = control / "ready.json"
    stop = control / "stop"
    ended = "server_exit"

    async def watch():
        nonlocal ended
        notified = False
        next_housekeeping=time.monotonic()+5
        while not server.should_exit:
            if server.started and not notified:
                create_only(ready, canonical({"pid": os.getpid(), "host": HOST, "port": PORT,
                                              "origin": ORIGIN, "share": False, "analytics": False}))
                notified = True
            stop_node = fixed_windows_path(stop, last_may_be_missing=True)
            if stop_node.exists() and stop_node.is_file():
                ended = "stop_requested"
                page._queue.close()
                server.should_exit = True
                return
            if time.monotonic() - start >= timeout:
                ended = "time_limit"
                page._queue.close()
                server.should_exit = True
                return
            if housekeeping is not None and time.monotonic()>=next_housekeeping:
                next_housekeeping=time.monotonic()+5
                try:
                    housekeeping()
                except (OSError,*ERRORS):
                    # Losing an optional cleanup check cannot interrupt local lookup.
                    pass
            await asyncio.sleep(0.06)

    monitor = asyncio.create_task(watch())
    def abort_if_monitor_failed(task):
        if not task.cancelled() and task.exception() is not None:
            server.should_exit = True
    monitor.add_done_callback(abort_if_monitor_failed)
    try:
        await initialize_embedded_browser(page)
        await server.serve(sockets=[listener])
    finally:
        monitor.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await monitor
        page._queue.close()
        create_only(control / "stopped.json", canonical({"pid": os.getpid(), "reason": ended}))
    if not server.started:
        raise PreviewError("the preview did not start")


def main(argv=None, *, managed_workbench=False, _offline_acceptance_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="build the app without touching any socket")
    mode.add_argument("--serve-local", action="store_true", help="only the configured IPv4 loopback, no sharing or telemetry")
    parser.add_argument("--run-dir", type=Path, required=True, help="a direct child of this candidate's runs")
    parser.add_argument("--control", required=True, help="a fresh local label for this process")
    parser.add_argument("--gradio-site", type=Path, required=True, help="existing Gradio/Uvicorn site-packages")
    parser.add_argument("--pdf-site", type=Path, required=True, help="existing isolated pypdf target directory")
    parser.add_argument("--limit-seconds", type=int, default=240, help="stop without a marker by this time")
    parser.add_argument("--restored", help="short name of a completed local restoration, never auto-created")
    arg = parser.parse_args(argv)
    if PORT_CHOICE.port is None:
        print(PORT_CHOICE.message, file=sys.stderr)
        return 2
    cap = 3600 if managed_workbench else 1200
    if not 30 <= arg.limit_seconds <= cap:
        parser.error(f"the local server time limit must be between 30 and {cap} seconds")

    try:
        work = runtime_home(arg.run_dir, create=True)
        const = child(child(work, "control"), arg.control, fresh=True)
        uploads = child(const, "upload-cache")
        offline_environment(child(const, "private"), uploads)
        restrict_preview(write_root=work, role="dry" if arg.dry_run else "server")
        class PreviewPolicy(asyncio.DefaultEventLoopPolicy):
            def new_event_loop(self):
                return PreviewLoop()
        asyncio.set_event_loop_policy(PreviewPolicy())

        async def assemble():
            gr, uvicorn, pdf = load_existing_packages(arg.gradio_site, arg.pdf_site)
            profile = work / "profile"
            if arg.restored is not None:
                profile = existing_restored(profile, arg.restored)
            store = ShelfStore(profile)
            answer_exchange = None
            if _offline_acceptance_factory is not None:
                # Internal dependency injection only: production CLI cannot enable this.
                if (not managed_workbench or work.name != "r21-edge-app" or
                        arg.restored or not arg.serve_local or PORT != 17864):
                    raise PreviewError("the offline fixture requires the verified disposable local test")
                answer_exchange = _offline_acceptance_factory(work)
                if getattr(answer_exchange,"synthetic_case_only",False) is not True:
                    raise PreviewError("the app may only attach the fixed synthetic browser fixture")
            elif arg.restored is None:
                # Queue plumbing is entirely local. No helper or credential is started/read here.
                answer_exchange = DailyAnswerBridge(const)
            page, app = app_graph(gr, store, uploads, answer_exchange=answer_exchange)
            cfg = uvicorn.Config(app, host=HOST, port=PORT, workers=1, interface="asgi3",
                                 loop="none", http="h11", ws="none", lifespan="on",
                                 access_log=False, log_level="warning", proxy_headers=False,
                                 timeout_graceful_shutdown=5, server_header=False)
            cfg.load()
            versions = {"gradio": gr.__version__, "uvicorn": uvicorn.__version__, "pypdf": pdf.__version__}
            return page, uvicorn.Server(cfg), versions, getattr(answer_exchange,"sweep_expired",None)

        with asyncio.Runner(loop_factory=PreviewLoop) as runner:
            page, server, versions, housekeeping = runner.run(assemble())
            if arg.dry_run:
                out = {"state": "dry_ready", "origin_unbound": ORIGIN, **versions,
                       "profile_mode": "existing_restored" if arg.restored is not None else "ordinary",
                       "rpc_actions": sorted({f.fn.__name__ for f in page.fns.values() if f.fn})}
                print(json.dumps(out, ensure_ascii=False))
                return 0
            stage = "socket"
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                    stage = "setsockopt_exclusive"
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    stage = "bind"
                    listener.bind((HOST, PORT))
                    stage = "listen"
                    listener.listen(64)
                    stage = "set_nonblocking"
                    listener.setblocking(False)
                    stage = "serve"
                    runner.run(lifecycle(server, page, listener, const, arg.limit_seconds, housekeeping))
            except OSError as exc:
                if stage == "serve":
                    raise
                emit_failure(stage, exc, HOST, PORT)
                print("文据未能完成本机监听，原因未确认；原始系统错误已保留，没有换端口，也没有停止其他程序。", file=sys.stderr, flush=True)
                return 3
        return 0
    except (PreviewError, *ERRORS) as exc:
        print(f"预览未能完成：{type(exc).__name__} {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
