"""The Strandly web portal on this computer, served with the project's own API handlers.

Takes the place of CloudFront, API Gateway, Cognito and the Lambda functions: it serves the built
portal, turns /api requests into the events the handlers expect, runs the functions that schedules
call, and does the background work (schedule upkeep, memory learning, GitHub mentions).
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
import logging
import os
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import boto3
import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

SOURCE = Path(os.environ["LOCAL_SOURCE"])
sys.path.insert(0, str(SOURCE / "dashboard" / "api"))

import handler as dashboard  # noqa: E402 - the portal's read/chat API, found through the path above

from strandly.core.config import Config, MentionPollerSettings  # noqa: E402
from strandly.ops.lambdas.check_runner import handler as check_runner  # noqa: E402
from strandly.ops.lambdas.mention_poller import handler as mention_poller  # noqa: E402
from strandly.ops.lambdas.scheduled import invoker  # noqa: E402
from strandly.ops.lambdas.schedules_api import handler as schedules_api  # noqa: E402

KEY = os.environ["LOCAL_KEY"]
PORT = int(os.environ["LOCAL_PORTAL_PORT"])
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
COOKIE = "strandly_local"
WEB = SOURCE / "dashboard" / "web-next" / "dist"
MAX_UPLOAD_SECONDS = 900
CSP = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https://github.com https://*.githubusercontent.com",
        "font-src 'self' data:",
        "connect-src 'self' https://api.github.com",
        "worker-src 'self'",
        "manifest-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
LOCKED = """<!doctype html><title>Strandly</title><body style="font:16px system-ui;max-width:32em;margin:4em auto">
<h1>Open Strandly from your terminal</h1><p>This portal is private to your computer. Use the link that
<code>docker compose logs app</code> shows; it signs this browser in.</p>"""

logger = logging.getLogger("strandly.local.portal")


# --- requests as the handlers expect them ----------------------------------------------------------


def _event(request: Request, body: bytes) -> dict[str, Any]:
    """An API Gateway v2 event whose access token belongs to this computer's owner."""
    segments = request.url.path.strip("/").split("/")
    return {
        "version": "2.0",
        "rawPath": request.url.path,
        "rawQueryString": request.url.query,
        "queryStringParameters": dict(request.query_params),
        "pathParameters": {"id": unquote(segments[2])} if len(segments) > 2 else None,
        "headers": {k: v for k, v in request.headers.items() if k != "cookie"},
        "body": base64.b64encode(body).decode() if body else "",
        "isBase64Encoded": bool(body),
        "requestContext": {
            "http": {"method": request.method, "path": request.url.path},
            "authorizer": {
                "jwt": {
                    "scopes": ["openid"],
                    "claims": {
                        "iss": os.environ["COGNITO_ISSUER"],
                        "token_use": "access",
                        "scope": "openid",
                        "sub": os.environ["LOCAL_OWNER_SUB"],
                    },
                }
            },
        },
    }


def _signed_in(request: Request) -> bool:
    return hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), KEY.encode())


def _refusal(request: Request) -> Response | None:
    if not _signed_in(request):
        return JSONResponse(
            {"error": "Open the link that `docker compose logs app` shows to sign in."}, 401
        )
    if request.method not in ("GET", "HEAD"):
        # A page on another site, or another local port, must not act through this browser.
        if request.headers.get("origin", "").removeprefix("http://") not in HOSTS:
            return JSONResponse({"error": "request from another page refused"}, 403)
    return None


async def api(request: Request) -> Response:
    if refusal := _refusal(request):
        return refusal
    event = _event(request, await request.body())
    schedules = request.url.path == "/api/schedules" or request.url.path.startswith(
        "/api/schedules/"
    )
    function = schedules_api.lambda_handler if schedules else dashboard.lambda_handler
    result = await run_in_threadpool(function, event)
    return Response(result["body"], result["statusCode"], result.get("headers"))


async def run_function(request: Request) -> Response:
    """What the emulator calls for a schedule fire or a Lambda invoke."""
    if not hmac.compare_digest(request.headers.get("x-local-key", "").encode(), KEY.encode()):
        return JSONResponse({"error": "forbidden"}, 403)
    function = {"invoker": invoker, "check-runner": check_runner}.get(request.path_params["name"])
    if function is None:
        return JSONResponse({"error": "no such function"}, 404)
    return JSONResponse(await run_in_threadpool(function.lambda_handler, await request.json()))


# --- uploads ---------------------------------------------------------------------------------------


def _ticket(key: str, content_type: str, size: int, expires: int) -> str:
    return hmac.new(
        KEY.encode(), json.dumps([key, content_type, size, expires]).encode(), hashlib.sha256
    ).hexdigest()


def _presign(_signer: Any, key: str, content_type: str, size: int) -> dict[str, Any]:
    """The browser posts the file to this server instead of to a bucket on another origin."""
    expires = int(time.time()) + MAX_UPLOAD_SECONDS
    return {
        "url": "/local/uploads",
        "fields": {
            "key": key,
            "type": content_type,
            "size": str(size),
            "expires": str(expires),
            "ticket": _ticket(key, content_type, size, expires),
        },
    }


async def upload(request: Request) -> Response:
    if refusal := _refusal(request):
        return refusal
    async with request.form() as form:
        try:
            key, content_type = str(form["key"]), str(form["type"])
            size, expires = int(str(form["size"])), int(str(form["expires"]))
            file = form["file"]
        except (KeyError, ValueError):
            return Response("incomplete upload", 400)
        valid = hmac.compare_digest(
            str(form.get("ticket", "")), _ticket(key, content_type, size, expires)
        )
        if not valid or expires < time.time() or isinstance(file, str) or file.size != size:
            return Response("upload not allowed", 403)
        await run_in_threadpool(
            boto3.client("s3").put_object,
            Bucket=os.environ["STRANDLY_SESSION_BUCKET"],
            Key=key,
            Body=file.file,
            ContentLength=size,
            ContentType=content_type,
        )
    return Response(status_code=204)


# --- the web app -----------------------------------------------------------------------------------


async def config(_request: Request) -> Response:
    split = lambda name: [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]  # noqa: E731
    return JSONResponse(
        {
            "dataSource": "live",
            "apiBase": f"http://{_request.headers['host']}",
            "portalIdentity": {
                "agentLogin": os.environ.get("STRANDLY_MENTION_HANDLE", "").lstrip("@"),
                "githubOrgs": [o for o in split("STRANDLY_ALLOWED_OWNERS") if "/" not in o],
            },
        },
        headers={"cache-control": "no-store"},
    )


async def web(request: Request) -> Response:
    if presented := request.query_params.get("key"):
        if not hmac.compare_digest(presented.encode(), KEY.encode()):
            return HTMLResponse(LOCKED, 403)
        response = RedirectResponse(
            "/", 303, {"referrer-policy": "no-referrer", "cache-control": "no-store"}
        )
        response.set_cookie(COOKIE, KEY, max_age=365 * 86400, httponly=True, samesite="strict")
        return response
    path = (WEB / request.url.path.lstrip("/")).resolve()
    if path.is_relative_to(WEB.resolve()) and path.is_file() and path.name != "index.html":
        return FileResponse(path)
    if not _signed_in(request):
        return HTMLResponse(LOCKED, 401)
    return FileResponse(WEB / "index.html", headers={"cache-control": "no-cache"})


class LocalOnly:
    """Refuse other host names (DNS rebinding) and add the deployed portal's browser protections."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        host = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"host"), "")
        if host not in HOSTS:
            await Response("unknown host", 421)(scope, receive, send)
            return

        async def protected(message: Any) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message["headers"],
                    (b"content-security-policy", CSP.encode()),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                ]
            await send(message)

        await self.app(scope, receive, protected)


# --- background work -------------------------------------------------------------------------------


def _every(seconds: float, name: str, work: Any) -> None:
    def loop() -> None:
        while True:
            try:
                work()
            except Exception:  # noqa: BLE001 - the next pass tries again
                logger.exception("%s failed", name)
            time.sleep(seconds)

    threading.Thread(target=loop, name=name, daemon=True).start()


def _owner_only(config: Config) -> MentionPollerSettings:
    """Upstream lets members of the Strands organizations start runs; here only the owner may."""
    return dataclasses.replace(_upstream_mentions(config), allowed_orgs=())


_upstream_mentions = Config.mention_poller.fget  # type: ignore[attr-defined]


def _start_background() -> None:
    _every(3600, "schedule upkeep", lambda: invoker.lambda_handler({"reconcile": True}))
    if os.environ.get("MEMORY_LEARNING", "on") == "on" and os.environ.get("ANTHROPIC_API_KEY"):
        from memory_learning import MemoryLearner

        learner = MemoryLearner(
            boto3.client("bedrock-agentcore"),
            os.environ["AGENTCORE_MEMORY_ID"],
            Path(os.environ["LOCAL_STATE"], "memory-learned.json"),
            timedelta(minutes=float(os.environ.get("MEMORY_IDLE_MINUTES") or 10)),
        )
        _every(60, "memory learning", learner.run_once)
    if os.environ.get("STRANDLY_GITHUB_TOKEN") and os.environ.get("STRANDLY_MENTION_HANDLE"):
        _every(
            float(os.environ.get("MENTION_POLL_SECONDS") or 300),
            "github mentions",
            mention_poller.lambda_handler,
        )


def main() -> None:
    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    logging.getLogger("strandly.local").setLevel(logging.INFO)
    dashboard.UploadSigner.presign = _presign
    Config.mention_poller = property(_owner_only)
    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    app = Starlette(
        routes=[
            Route("/api/{path:path}", api, methods=methods),
            Route("/local/uploads", upload, methods=["POST"]),
            Route("/internal/functions/{name}", run_function, methods=["POST"]),
            Route("/config.json", config),
            Route("/{path:path}", web),
        ]
    )
    app.add_middleware(LocalOnly)
    _start_background()
    # The container's port is published on this computer's 127.0.0.1 only (compose.yaml).
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
