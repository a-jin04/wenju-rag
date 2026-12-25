"""Transport helpers for the private Windows preview acceptance, not a launcher."""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
import ctypes
from ctypes import wintypes as wt
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time
from uuid import uuid4

from local_manual import create_only
from preview_support import HOST, ORIGIN, PORT, ROOT, PreviewError, child


class _TCP4(ctypes.Structure):
    _fields_ = [(n, wt.DWORD) for n in ("state", "local", "port", "remote", "remoteport", "pid")]


class _TCP6(ctypes.Structure):
    _fields_ = [("local", ctypes.c_ubyte * 16), ("scope", wt.DWORD), ("port", wt.DWORD),
                ("remote", ctypes.c_ubyte * 16), ("remote_scope", wt.DWORD), ("remoteport", wt.DWORD),
                ("state", wt.DWORD), ("pid", wt.DWORD)]


def listener_rows(port: int | None = PORT):
    """Read only the listeners relevant to the approved port from the Windows TCP table."""
    query = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    query.argtypes = (ctypes.c_void_p, ctypes.POINTER(wt.DWORD), wt.BOOL, wt.ULONG, ctypes.c_int, wt.ULONG)
    query.restype = wt.DWORD
    items = []
    for af, dtype in ((socket.AF_INET, _TCP4), (socket.AF_INET6, _TCP6)):
        size = wt.DWORD(0)
        table_class = 3  # TCP_TABLE_OWNER_PID_LISTENER
        rc = query(None, ctypes.byref(size), False, af, table_class, 0)
        if rc not in (0, 122):
            raise PreviewError(f"cannot verify Windows TCP listener table (error {rc})")
        for _ in range(4):
            if not 4 <= size.value <= 8_000_000:
                raise PreviewError("unexpected Windows TCP listener table size")
            buffer = ctypes.create_string_buffer(size.value)
            rc = query(buffer, ctypes.byref(size), False, af, table_class, 0)
            if rc == 122:  # Windows may grow the table between the two reads.
                continue
            if rc != 0:
                raise PreviewError(f"cannot read Windows TCP listener table (error {rc})")
            count = wt.DWORD.from_buffer_copy(buffer).value
            stride = ctypes.sizeof(dtype)
            if 4 + count * stride > len(buffer):
                raise PreviewError("malformed Windows TCP listener table")
            for i in range(count):
                row = dtype.from_buffer_copy(buffer, 4 + i * stride)
                number = socket.ntohs(row.port & 0xffff)
                if port is None or number == port:
                    addr = (socket.inet_ntoa(struct.pack("=I", row.local)) if af == socket.AF_INET
                            else socket.inet_ntop(socket.AF_INET6, bytes(row.local)))
                    items.append({"host": addr, "port": number, "pid": int(row.pid)})
            break
        else:
            raise PreviewError("Windows TCP listener table kept changing")
    return sorted(items, key=lambda x: (x["host"], x["pid"]))


class Launcher:
    """Own at most one initial test listener and one explicit same-port restart."""

    def __init__(self, work: Path, gradio: Path, pdf: Path):
        self.work, self.gradio, self.pdf = work, gradio, pdf
        self.allowed_now = False
        self.starts = 0
        self.stops = []
        self.bindings = []

    def allow_child(self, args) -> bool:
        return bool(self.allowed_now and self.starts < 2 and Path(args[0]) == Path(sys.executable)
                    and Path(args[2]) == ROOT)

    @contextmanager
    def session(self, name: str):
        if self.starts >= 2 or name not in {"first", "restart"}:
            raise PreviewError("only the approved initial start and one same-port restart are allowed")
        if listener_rows():
            raise PreviewError(f"port {PORT} is occupied; stopped without touching another process")
        log_root = child(self.work, "logs")
        log = log_root / (name + ".txt")
        cmd = [str(sys.executable), "-I", "-B", "-S", "-X", "utf8", str(ROOT/"run_local_preview.py"),
               "--serve-local", "--run-dir", str(self.work), "--control", name,
               "--gradio-site", str(self.gradio), "--pdf-site", str(self.pdf), "--limit-seconds", "110"]
        with log.open("xb") as initial:
            self.allowed_now = True
            try:
                process = subprocess.Popen(cmd, executable=sys.executable, cwd=str(ROOT),
                                           stdout=initial, stderr=subprocess.STDOUT,
                                           creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
            finally:
                self.allowed_now = False
            self.starts += 1
        owner = self.work/"control"/name
        ready = owner/"ready.json"
        try:
            for _ in range(140):
                if process.poll() is not None:
                    raise PreviewError(f"preview exited before readiness ({process.returncode}): {log.read_text(encoding='utf-8',errors='replace')[-2600:]}")
                if ready.is_file():
                    data = json.loads(ready.read_text(encoding="utf-8"))
                    expected = [{"host": HOST, "port": PORT, "pid": process.pid}]
                    process_listeners = [row for row in listener_rows(None) if row["pid"] == process.pid]
                    if (data.get("pid") != process.pid or data.get("host") != HOST or data.get("port") != PORT
                            or data.get("share") is not False or data.get("analytics") is not False
                            or listener_rows() != expected or process_listeners != expected):
                        raise PreviewError("independent Windows inspection did not confirm an exclusive loopback listener")
                    self.bindings.extend(expected)
                    break
                time.sleep(0.08)
            else:
                raise PreviewError(f"preview readiness timed out: {log.read_text(encoding='utf-8',errors='replace')[-2000:]}")
            yield process
        finally:
            original_error = sys.exception()
            try:
                self.stop(process, owner)
            except PreviewError as cleanup_error:
                if original_error is not None:
                    raise PreviewError(f"{original_error}; shutdown diagnostic: {cleanup_error}") from original_error
                raise

    def stop(self, process, owner):
        forced = False
        if process.poll() is None:
            token = owner/"stop"
            try:
                if owner.is_dir() and not token.exists():
                    create_only(token, b"end this preview process\n")
                process.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                # This never operates on a name or scanned PID; only on the
                # specific subprocess handle returned from our own launch.
                forced = True
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=6)
        last = owner/"stopped.json"
        record = json.loads(last.read_text(encoding="utf-8")) if last.is_file() else {}
        listeners = listener_rows(None)
        current = {"pid": process.pid, "exit_code": process.returncode, "forced": forced,
                   "graceful_marker": record.get("reason"),
                   "own_listener_gone": not any(row["pid"] == process.pid for row in listeners),
                   "port_free": not any(row["port"] == PORT for row in listeners)}
        self.stops.append(current)
        if (forced or process.returncode != 0 or record.get("reason") != "stop_requested"
                or current["own_listener_gone"] is not True or current["port_free"] is not True):
            raise PreviewError(f"preview shutdown not verified as graceful: {current}")


@asynccontextmanager
async def protocol_client(httpx, *, transport=None):
    """Use real HTTP only to the constant loopback, or exact ASGI in dry tests."""
    async with httpx.AsyncClient(
        base_url=ORIGIN, transport=transport, trust_env=False, follow_redirects=False,
        headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
        timeout=httpx.Timeout(18.0, connect=2.5),
    ) as conn:
        yield Protocol(conn)


class Protocol:
    def __init__(self, conn):
        self.conn = conn
        self.session = uuid4().hex
        self.actions = []
        self.components = {}
        self.dependencies = {}
        self.guards = {}

    async def initialize(self):
        home = await self.conn.get("/")
        if home.status_code != 200 or "text/html" not in home.headers.get("content-type", ""):
            raise PreviewError(f"preview home did not serve HTML (status {home.status_code})")
        if "connect-src 'self'" not in home.headers.get("content-security-policy", ""):
            raise PreviewError("missing same-origin connection policy on the real HTML")
        cfg = await self.conn.get("/config")
        if cfg.status_code != 200:
            raise PreviewError(f"cannot load Gradio page configuration: {cfg.status_code}")
        ui = cfg.json()
        self.components = {row["id"]:row.get("props",{}).get("elem_id") for row in ui.get("components",[])}
        self.dependencies = {row["api_name"]:row for row in ui.get("dependencies",[])
                             if isinstance(row.get("api_name"), str)}
        if any(action not in self.dependencies for action in ("add_document","reread_shelf","find_original",
                                                              "show_source","remove_document")):
            raise PreviewError(f"the documented Gradio actions are missing in config: {list(self.dependencies)}")
        startup = await self.conn.get("/gradio_api/startup-events")
        if not startup.is_success:
            raise PreviewError(f"Gradio queue startup failed with {startup.status_code}")
        self.guards.update(home=home.status_code, config=cfg.status_code, startup=startup.status_code)

    async def check_routes(self):
        checks = (
            ("host_mismatch", "GET", "/", {"Host": "unexpected.invalid"}, None),
            ("cross_origin", "POST", "/gradio_api/queue/join", {"Origin": "http://outside.invalid",
                                                               "Sec-Fetch-Site": "cross-site"}, {}),
            ("raw_files_denied", "GET", "/gradio_api/file=synthetic-reference.pdf", {}, None),
            ("proxy_denied", "GET", "/gradio_api/proxy=synthetic-only", {}, None),
        )
        for name, method, path, headers, body in checks:
            response = await self.conn.request(method, path, headers=headers, json=body)
            if response.status_code != 403:
                raise PreviewError(f"unexpected status for same-origin preview guard: {name} {response.status_code}")
            self.guards[name] = response.status_code

    async def upload(self, path: Path, content_type: str, upload_root: Path):
        with path.open("rb") as f:
            posted = await self.conn.post("/gradio_api/upload", files={"files":(path.name, f, content_type)})
        if not posted.is_success:
            raise PreviewError(f"local multipart upload failed with {posted.status_code}")
        [stored] = posted.json()
        signed = Path(stored)
        if not signed.is_relative_to(upload_root) or not signed.is_file() or signed.name != path.name:
            raise PreviewError("uploaded sample did not stay inside the owned local upload cache")
        return {"path": str(signed), "orig_name": path.name, "size": path.stat().st_size, "mime_type": content_type,
                "meta":{"_type":"gradio.FileData"}}

    async def fire(self, name, args):
        dep = self.dependencies[name]
        sub = await self.conn.post("/gradio_api/queue/join",
                                   json={"fn_index":dep["id"],"session_hash":self.session,"data":args})
        if not sub.is_success:
            raise PreviewError(f"Gradio declined {name} with status {sub.status_code}")
        eid = sub.json()["event_id"]
        events = await self.conn.get("/gradio_api/queue/data", params={"session_hash":self.session})
        hits = []
        for line in events.text.splitlines():
            if line.startswith("data: "):
                payload = json.loads(line[6:])
                if payload.get("event_id")==eid and payload.get("msg")=="process_completed":
                    hits.append(payload)
        if len(hits)!=1 or not hits[0].get("success"):
            raise PreviewError(f"Gradio did not complete the isolated {name} action: {events.text[:600]}")
        data = hits[0]["output"]["data"]
        if len(data)!=len(dep["outputs"]):
            raise PreviewError("Gradio returned mismatched callback outputs")
        self.actions.append(name)
        return {self.components[i]:v for i,v in zip(dep["outputs"],data) if self.components.get(i)}
