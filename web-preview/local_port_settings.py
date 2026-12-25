"""A strict, explicit Windows-local endpoint setting and read-only startup diagnostics."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import re
import stat
import subprocess

from local_manual import fixed_windows_path

HOST = "127.0.0.1"
DEFAULT_PORT = 7864
PORT_FILE = "localhost-port.txt"
LOW = 1024
HIGH = 65535
_SMALL = 64
_RANGE = re.compile(r"^\s*([0-9]{1,5})\s+([0-9]{1,5})\s*(\*)?\s*$", re.ASCII)
_PORT = re.compile(r"[0-9]{1,5}\Z", re.ASCII)


@dataclass(frozen=True)
class PortChoice:
    port: int | None
    state: str
    message: str


@dataclass(frozen=True)
class FirstCheck:
    state: str
    message: str
    observed: int | None = None

    @property
    def blocks_start(self):
        return self.state in {"port_occupied", "windows_port_reserved", "listener_table_unavailable"}


def valid_port(number):
    return type(number) is int and LOW <= number <= HIGH


def parse_port(raw):
    if not isinstance(raw, bytes) or not raw or len(raw)>_SMALL:
        raise ValueError("local port config must contain one short ASCII number")
    text=raw.decode("utf-8-sig").strip()
    if not _PORT.fullmatch(text) or not valid_port(int(text)):
        raise ValueError("invalid local TCP port")
    return int(text)


def load_port_choice(root: Path):
    """Read only this candidate's optional, ordinary config file; never scan ports."""
    try:
        p=fixed_windows_path(root/PORT_FILE,last_may_be_missing=True)
        if not p.exists():
            return PortChoice(DEFAULT_PORT,"default","使用默认本机端口。")
        info=p.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size>_SMALL or (
            getattr(info,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x0400)
        ):
            raise ValueError("not an ordinary small configuration file")
        with p.open("rb") as f:
            data=f.read(_SMALL+1)
        return PortChoice(parse_port(data),"manual","使用此候选显式选择的本机端口。")
    except (OSError,ValueError,RuntimeError):
        return PortChoice(None,"invalid",
            f"{PORT_FILE} 只接受一个 {LOW} 到 {HIGH} 的数字。请核对文件；本次不自动换端口。")


def parse_ipv4_tcp_excluded_ranges(stdout):
    """Return valid numeric ranges, not the Windows-localized surrounding text."""
    if not isinstance(stdout,(str,bytes)):
        return None
    if isinstance(stdout,bytes):
        stdout=stdout.decode("ascii","ignore")
    seen=[]
    for line in stdout.splitlines():
        m=_RANGE.fullmatch(line)
        if m:
            start,end=map(int,m.groups()[:2])
            if not 1<=start<=end<=HIGH:
                return None
            seen.append((start,end))
    # A failed/unrecognized table is not proof that the port is free.
    return tuple(seen) if seen else None


def windows_ipv4_tcp_excluded_ranges():
    """Query the authoritative Windows command without elevation requests or configuration changes."""
    if os.name!="nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k=ctypes.WinDLL("kernel32",use_last_error=True)
        fn=k.GetSystemDirectoryW
        fn.argtypes=(wintypes.LPWSTR,wintypes.UINT)
        fn.restype=wintypes.UINT
        size=32768
        buffer=ctypes.create_unicode_buffer(size)
        chars=fn(buffer,size)
        if not 0<chars<size:
            return None
        command=fixed_windows_path(Path(buffer.value)/"netsh.exe")
        result=subprocess.run([str(command),"interface","ipv4","show","excludedportrange","protocol=tcp"],
                              stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW,timeout=4,check=False)
        if result.returncode!=0 or len(result.stdout)>256_000:
            return None
        return parse_ipv4_tcp_excluded_ranges(result.stdout)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
        return None


def first_check(port, get_listeners, get_exclusions=windows_ipv4_tcp_excluded_ranges):
    """A snapshot, not a guarantee. A clear or unknown reservation permits only the caller's one bind."""
    if not valid_port(port):
        raise ValueError("unexpected TCP port in preflight")
    try:
        listeners=get_listeners(port)
        if not isinstance(listeners,list):
            raise ValueError("missing listener table")
    except (OSError,ValueError,RuntimeError):
        return FirstCheck("listener_table_unavailable","无法核对当前监听归属。没有启动或停止任何程序。")
    if listeners:
        return FirstCheck("port_occupied",
            f"本机端口 {port} 已有监听。本次没有启动、换端口或停止其他程序。",len(listeners))
    try:
        ranges=get_exclusions()
    except (OSError,ValueError,RuntimeError):
        ranges=None
    if ranges is not None:
        for low,high in ranges:
            if low<=port<=high:
                return FirstCheck("windows_port_reserved",
                    f"Windows 当前把 {port} 列在 TCP 保留范围 {low}–{high}。未尝试绑定或自动换端口。",0)
        return FirstCheck("local_preflight_snapshot",
            "当前未见监听或匹配的 Windows 保留条目；最终是否能启动以唯一的一次绑定为准。",0)
    return FirstCheck("reservations_uncertain",
        "未见现有监听，但没能读到 Windows 保留清单；若绑定失败，保留原始系统错误，不猜原因。",0)


def owned_ready_binding(record, ready, lookup):
    """Stop using the live owner's recorded port, not a current or newly edited config file."""
    if not isinstance(record,dict) or not isinstance(ready,dict):
        return False
    port,pid=record.get("port"),record.get("pid")
    if not valid_port(port) or type(pid) is not int or pid<=0:
        return False
    row={"host":HOST,"port":port,"pid":pid}
    return (ready.get("pid")==pid and ready.get("host")==HOST and ready.get("port")==port and
            ready.get("origin")==f"http://{HOST}:{port}" and lookup(port)==[row])
