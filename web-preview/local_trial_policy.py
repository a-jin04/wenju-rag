"""Same-origin policy for a future, separately approved loopback trial.

This defines an ASGI guard only; it does not create a server. Uploads use the
ordinary Gradio upload route, but the browser cannot fetch raw local files or
use the app as an HTTP proxy. Text excerpts are returned by the reader callbacks.
"""
from __future__ import annotations

from urllib.parse import urlsplit


class LocalOnlyDocuments:
    def __init__(self, app, *, origin: str):
        parsed = urlsplit(origin)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.netloc != f"127.0.0.1:{parsed.port}" or parsed.path
                or parsed.query or parsed.fragment or origin != f"http://{parsed.netloc}"):
            raise ValueError("This candidate accepts only an explicit IPv4 loopback origin.")
        self.app = app
        self.origin = origin.encode("ascii")
        self.host = parsed.netloc.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http":
            from starlette.responses import PlainTextResponse

            path = scope["path"]
            route = path.removeprefix("/gradio_api/").lstrip("/").casefold()
            hosts = [v for k, v in scope["headers"] if k == b"host"]
            origins = [v for k, v in scope["headers"] if k == b"origin"]
            sites = [v for k, v in scope["headers"] if k == b"sec-fetch-site"]
            expected_link = (hosts == [self.host] and origins in ([], [self.origin])
                             and sites in ([], [b"same-origin"], [b"none"]))
            write_method = scope["method"] not in ("GET", "HEAD", "OPTIONS")
            same_origin_write = not write_method or origins == [self.origin] or sites == [b"same-origin"]
            forbidden_route = route.startswith(("proxy=", "proxy/", "file=", "file/"))
            if not expected_link or not same_origin_write or forbidden_route:
                await PlainTextResponse("此本机候选不允许该来源或原文件访问。", status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def local_app_kwargs(origin: str):
    from starlette.middleware import Middleware

    return {"middleware": [Middleware(LocalOnlyDocuments, origin=origin)]}

