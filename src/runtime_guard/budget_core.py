"""demo budget/token guard: tiktoken-based input estimate, hard output cap,
provider/model whitelist, synchronous/async coverage, persisted ledger.

The cost number is a reservation estimate, not an invoice or strict money bound.
Unknown provider paths/models are blocked rather than priced by guesswork.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

LEDGER = Path(os.environ.get("RAG_BUDGET_LEDGER", "/probe/runtime/sessions/default/budget_ledger.json"))
LIMIT = float(os.environ.get("RAG_BUDGET_CNY", "0.20"))
PHASE = os.environ.get("RAG_BUDGET_PHASE", "app")

PRICES = {
    "embedding_input_cny_per_m": 0.5,      # text-embedding-v4, Beijing, 2026-12-07
    "chat_input_cny_per_m": 0.30 * 8,      # deepseek-flash peak cache-miss, USD->CNY 8
    "chat_output_cny_per_m": 1.20 * 8,
    "rerank_input_cny_per_m": 0.5,         # qwen3-rerank, Beijing, 2026-12-07
    "token_bound_factor": 1.5,
}
def _parse_limits(value: str):
    out = {}
    for part in value.split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = int(v)
    return out


LIMITS = _parse_limits(os.environ.get("RAG_BUDGET_LIMITS", "embedding:6,chat:4,rerank:6"))
PROVIDER_HOSTS = {"api.deepseek.com", "dashscope.aliyuncs.com"}
MAAS_SUFFIX = ".maas.aliyuncs.com"

_LOCK = threading.Lock()
_ENC = None


class DemoBudgetLimitError(RuntimeError):
    """A request was blocked by the demo ledger before provider dispatch."""


def _encoder():
    global _ENC
    if _ENC is None:
        import tiktoken
        _ENC = tiktoken.get_encoding("cl100k_base")
    return _ENC


def _count_text(value) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(_encoder().encode(value))
    return len(_encoder().encode(json.dumps(value, ensure_ascii=False)))


@contextmanager
def _file_lock():
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        with _LOCK:
            yield
        return
    with open(str(LEDGER) + ".lock", "a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _load():
    if LEDGER.exists():
        return json.loads(LEDGER.read_text(encoding="utf-8-sig"))
    return {
        "limit_cny": LIMIT,
        "prices": PRICES,
        "limits": LIMITS,
        "spent_estimate_cny": 0.0,
        "requests": [],
        "blocked": [],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def _save(data):
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(LEDGER)


def classify(host: str, path: str, body: dict) -> str:
    model = body.get("model")
    if host == "api.deepseek.com" and path.endswith("/chat/completions") and model == "deepseek-flash":
        return "chat"
    if host == "dashscope.aliyuncs.com" and path.endswith("/embeddings") and model == "text-embedding-v4":
        return "embedding"
    if (
        ("/rerank" in path or "/reranks" in path)
        and model == "qwen3-rerank"
        and (host == "dashscope.aliyuncs.com" or host.endswith(MAAS_SUFFIX))
    ):
        return "rerank"
    raise RuntimeError(f"demo unknown provider path/model: host={host} path={path} model={model}")


def estimate(kind: str, body: dict) -> dict:
    if kind == "embedding":
        items = body.get("input", "")
        if isinstance(items, list):
            tokens = sum(_count_text(x) for x in items)
        else:
            tokens = _count_text(items)
        output_max = 0
        price = PRICES["embedding_input_cny_per_m"]
        cost = (tokens * PRICES["token_bound_factor"]) / 1_000_000 * price
    elif kind == "chat":
        messages = body.get("messages", [])
        tokens = sum(_count_text(m.get("role", "")) + _count_text(m.get("content", "")) + 4 for m in messages) + 3
        output_max = int(body.get("max_tokens") or 0)
        if output_max <= 0:
            raise RuntimeError("demo chat request has no explicit max_tokens; refusing unknown output cap")
        cost = (
            (tokens * PRICES["token_bound_factor"]) / 1_000_000 * PRICES["chat_input_cny_per_m"]
            + output_max / 1_000_000 * PRICES["chat_output_cny_per_m"]
        )
    elif kind == "rerank":
        query = body.get("query", body.get("input", {}).get("query", ""))
        docs = body.get("documents", body.get("input", {}).get("documents", []))
        tokens = _count_text(query) + sum(_count_text(d) for d in docs)
        output_max = 0
        cost = (tokens * PRICES["token_bound_factor"]) / 1_000_000 * PRICES["rerank_input_cny_per_m"]
    else:
        raise RuntimeError(f"demo unknown kind: {kind}")
    return {
        "input_tokens_tiktoken": tokens,
        "input_token_bound": math.ceil(tokens * PRICES["token_bound_factor"]),
        "output_max_tokens": output_max,
        "cost_estimate_cny": round(cost, 8),
    }


def charge(kind: str, body: dict, host: str, path: str) -> dict:
    est = estimate(kind, body)
    with _file_lock():
        data = _load()
        counts = data.setdefault("counts", {})
        limits = data.get("limits", LIMITS)
        used = int(counts.get(kind, 0))
        if used >= limits[kind]:
            event = {"phase": PHASE, "kind": kind, "host": host, "path": path,
                     "model": body.get("model"), "blocked": "request_count",
                     "used": used, "limit": limits[kind], "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            data.setdefault("blocked", []).append(event)
            _save(data)
            raise DemoBudgetLimitError(f"demo {kind} request cap blocked: {used + 1} > {limits[kind]}")
        spent = float(data.get("spent_estimate_cny", 0.0))
        projected = spent + est["cost_estimate_cny"]
        event = {
            "seq": len(data.get("requests", [])) + 1,
            "phase": PHASE,
            "kind": kind,
            "host": host,
            "path": path,
            "model": body.get("model"),
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            **est,
            "spent_estimate_before_cny": round(spent, 8),
            "spent_estimate_after_cny": round(projected, 8),
        }
        if projected > float(data.get("limit_cny", LIMIT)):
            data.setdefault("blocked", []).append({**event, "blocked": "budget"})
            _save(data)
            raise DemoBudgetLimitError(
                f"demo budget guard blocked: projected ¥{projected:.6f} > limit ¥{data.get('limit_cny', LIMIT):.2f}")
        data["spent_estimate_cny"] = round(projected, 8)
        data.setdefault("requests", []).append(event)
        data["counts"] = {**counts, kind: used + 1}
        data["updated_at"] = event["at"]
        _save(data)
        return event
