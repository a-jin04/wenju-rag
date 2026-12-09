"""Demo sitecustomize: provider/model-whitelisted budget guard + top20 patch.

Loaded when this directory is on PYTHONPATH. Paths/limits come from environment:
  RAG_BUDGET_LEDGER, RAG_BUDGET_CNY, RAG_BUDGET_LIMITS,
  RAG_BUDGET_PHASE, RAG_GUARD_ERROR, RAG_TOP20, RAG_TOP20_LOG
"""
from __future__ import annotations

import json
import os
from pathlib import Path

PROVIDER_HOSTS = {"api.deepseek.com", "dashscope.aliyuncs.com"}
MAAS_SUFFIX = ".maas.aliyuncs.com"
ERROR_FILE = Path(os.environ.get("RAG_GUARD_ERROR", "/probe/runtime/guard_error.txt"))


def _is_provider(host: str) -> bool:
    return host in PROVIDER_HOSTS or host.endswith(MAAS_SUFFIX)


try:
    import sys

    sys.path.insert(0, "/probe/src/runtime_guard")
    import budget_core
    import httpx

    def _guard(request) -> None:
        if not _is_provider(request.url.host):
            return
        body = json.loads(request.content)
        kind = budget_core.classify(request.url.host, request.url.path, body)
        budget_core.charge(kind, body, request.url.host, request.url.path)

    if not getattr(httpx.Client.send, "_demo_guarded", False):
        _orig_sync = httpx.Client.send

        def _sync_send(self, request, *args, **kwargs):
            _guard(request)
            return _orig_sync(self, request, *args, **kwargs)

        _sync_send._demo_guarded = True
        httpx.Client.send = _sync_send

    if not getattr(httpx.AsyncClient.send, "_demo_guarded", False):
        _orig_async = httpx.AsyncClient.send

        async def _async_send(self, request, *args, **kwargs):
            _guard(request)
            return await _orig_async(self, request, *args, **kwargs)

        _async_send._demo_guarded = True
        httpx.AsyncClient.send = _async_send
except Exception as exc:  # fail closed for provider traffic if guard cannot load
    try:
        ERROR_FILE.parent.mkdir(parents=True, exist_ok=True)
        ERROR_FILE.write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
    except Exception:
        pass
    try:
        import httpx

        _orig_sync = httpx.Client.send
        _orig_async = httpx.AsyncClient.send

        def _blocked_sync(self, request, *args, **kwargs):
            if _is_provider(request.url.host):
                raise RuntimeError("demo budget guard unavailable; provider request blocked")
            return _orig_sync(self, request, *args, **kwargs)

        async def _blocked_async(self, request, *args, **kwargs):
            if _is_provider(request.url.host):
                raise RuntimeError("demo budget guard unavailable; provider request blocked")
            return await _orig_async(self, request, *args, **kwargs)

        httpx.Client.send = _blocked_sync
        httpx.AsyncClient.send = _blocked_async
    except Exception:
        pass


# Optional display-only Chinese adaptation (disabled unless RAG_UI_ZH=1).
if os.environ.get("RAG_UI_ZH", "0") == "1":
    try:
        import sys as _sys_zh

        _sys_zh.path.insert(0, "/probe/src/ui_zh")
        import kotaemon_ui_zh

        kotaemon_ui_zh.install()
    except Exception as _exc_zh:
        try:
            _Path_zh = Path(
                os.environ.get("RAG_UI_ZH_LOG", "/probe/runtime/ui_zh_log.txt")
            )
            _Path_zh.parent.mkdir(parents=True, exist_ok=True)
            _Path_zh.write_text(
                f"{type(_exc_zh).__name__}: {_exc_zh}", encoding="utf-8"
            )
        except Exception:
            pass


# Optional read-only retrieval-stage observation (disabled unless enabled).
if os.environ.get("RAG_RETRIEVAL_TRACE", "0") == "1":
    try:
        import sys as _sys_trace

        _sys_trace.path.insert(0, "/probe/src/retrieval_trace")
        import runtime_trace as _runtime_trace

        _runtime_trace.install()
    except Exception as _exc_trace:
        try:
            _Path_trace = Path(
                os.environ.get(
                    "RAG_RETRIEVAL_TRACE_LOG",
                    "/probe/runtime/retrieval_trace_install.json",
                )
            )
            _Path_trace.parent.mkdir(parents=True, exist_ok=True)
            _Path_trace.write_text(
                f"{type(_exc_trace).__name__}: {_exc_trace}", encoding="utf-8"
            )
        except Exception:
            pass


# Product branding and page styles are loaded before the app creates Blocks.
if os.environ.get("RAG_PRODUCT_UI", "0") == "1":
    product_log = Path(os.environ.get("RAG_PRODUCT_UI_LOG", "/probe/runtime/product_ui.txt"))
    try:
        import sys

        sys.path.insert(0, "/probe/src/product_ui")
        from product_ui import install as install_product_ui

        product_status = install_product_ui()
    except Exception as exc:
        product_status = f"{type(exc).__name__}: {exc}"
    try:
        product_log.parent.mkdir(parents=True, exist_ok=True)
        product_log.write_text(product_status, encoding="utf-8")
    except OSError:
        pass


# Fixed first-version candidate count: top_k(5) * 4 = 20.
if os.environ.get("RAG_TOP20", "1") == "1":
    try:
        import sys as _sys

        _sys.path.insert(0, "/app")
        from kotaemon.indices.vectorindex import VectorRetrieval as _VR

        _VR.first_round_top_k_mult = 4
        _Path = Path(os.environ.get("RAG_TOP20_LOG", "/probe/runtime/top20_patch.txt"))
        _Path.parent.mkdir(parents=True, exist_ok=True)
        _Path.write_text("ok", encoding="utf-8")
    except Exception as _exc:
        try:
            _Path = Path(os.environ.get("RAG_TOP20_LOG", "/probe/runtime/top20_patch.txt"))
            _Path.parent.mkdir(parents=True, exist_ok=True)
            _Path.write_text(f"{type(_exc).__name__}: {_exc}", encoding="utf-8")
        except Exception:
            pass
