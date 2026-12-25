"""Report native values from the original, already-caught, exact-loopback failure."""
from __future__ import annotations
import json
import sys
from local_port_settings import HOST, valid_port

_SOCKET_STAGES = {"socket", "setsockopt_exclusive", "bind", "listen", "set_nonblocking"}


def _integer(value):
    return value if type(value) is int else None


def failure_packet(stage, exc, host, port):
    if stage not in _SOCKET_STAGES or host != HOST or not valid_port(port) or not isinstance(exc, OSError):
        raise ValueError("diagnostic evidence is confined to the fixed loopback socket")
    raw_errno = _integer(getattr(exc, "errno", None))
    raw_winerror = _integer(getattr(exc, "winerror", None))
    possible_winsock = next((n for n in (raw_winerror, raw_errno)
                             if n is not None and 10000 <= n <= 11999), None)
    return {
        "stage": stage,
        "port_failure_reason": "unclassified_from_socket_error_only",
        "exception_type": type(exc).__name__,
        "errno": raw_errno,
        "winerror": raw_winerror,
        "winsock_from_exception": possible_winsock,
        "native_text": getattr(exc, "strerror", None),
        "exact_endpoint": {"host": host, "port": port, "family": "AF_INET", "type": "SOCK_STREAM"},
        "socket_option": "SO_EXCLUSIVEADDRUSE",
        "fallback_attempted": False,
    }


def emit_failure(stage, exc, host, port):
    packet = failure_packet(stage, exc, host, port)
    print("WENJU_SOCKET_FAILURE " + json.dumps(packet, ensure_ascii=False), file=sys.stderr, flush=True)
