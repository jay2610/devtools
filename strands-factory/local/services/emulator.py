"""The AWS services Strandly needs, on this computer: MiniStack plus what it doesn't do itself.

Runs in its own virtualenv (ministack only). Around MiniStack's ASGI app this adds:
- a private key: every request must be signed with this installation's random access key id;
- InvokeAgentRuntime, forwarded to the local agent (MiniStack only returns an echo);
- Lambda invokes and schedule fires, forwarded to the portal process, which runs Strandly's handlers;
- a save every SAVE_SECONDS, because MiniStack writes most state only on a clean stop.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote

from hypercorn.asyncio import serve
from hypercorn.config import Config
from ministack import app as ministack
from ministack.core import persistence
from ministack.services import eventbridge, scheduler

KEY = os.environ["LOCAL_KEY"]
ACCESS_KEY = os.environ["AWS_ACCESS_KEY_ID"]
AGENT_URL = os.environ["LOCAL_AGENT_URL"]
PORTAL_URL = os.environ["LOCAL_PORTAL_URL"]
SAVE_SECONDS = 20
SCHEDULED_TIME = "<aws.scheduler.scheduled-time>"
_INVOKE_AGENT = re.compile(r"^/runtimes/[^/]+/invocations$")
_INVOKE_LAMBDA = re.compile(r"^/2015-03-31/functions/([^/]+)/invocations$")
_CREDENTIAL = re.compile(r"Credential=([^/,\s]+)/")
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

logger = logging.getLogger("strandly.local.emulator")


def _authorized(scope: dict) -> bool:
    headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
    found = _CREDENTIAL.search(headers.get("authorization", ""))
    presented = found.group(1) if found else ""
    if not presented:
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        presented = (query.get("X-Amz-Credential") or [""])[0].split("/")[0]
    return hmac.compare_digest(presented, ACCESS_KEY)


async def _reply(send, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
    head = {"content-type": "application/json", **(headers or {})}
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(k.encode(), v.encode()) for k, v in head.items()],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _body(receive) -> bytes:
    parts = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return b"".join(parts)
        parts.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(parts)


def _post(url: str, body: bytes, headers: dict[str, str], timeout: float):
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"content-type": "application/json", "x-local-key": KEY, **headers},
    )
    try:
        return _open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        return error


async def _invoke_agent(scope, receive, send) -> None:
    session = next(
        (
            v.decode()
            for k, v in scope["headers"]
            if k.lower() == b"x-amzn-bedrock-agentcore-runtime-session-id"
        ),
        "",
    )
    body = await _body(receive)
    try:
        response = await asyncio.to_thread(
            _post,
            f"{AGENT_URL}/invocations",
            body,
            {
                "x-amzn-bedrock-agentcore-runtime-session-id": session,
                "accept": "text/event-stream, application/json",
            },
            3600,
        )
    except OSError as error:
        logger.warning("the local agent did not answer: %s", error)
        await _reply(
            send,
            502,
            b'{"message": "the local agent is not running"}',
            {"x-amzn-errortype": "RuntimeClientError"},
        )
        return
    with response:
        await send(
            {
                "type": "http.response.start",
                "status": response.status,
                "headers": [
                    (
                        b"content-type",
                        (response.headers.get("content-type") or "application/json").encode(),
                    ),
                    (b"x-amzn-bedrock-agentcore-runtime-session-id", session.encode()),
                ],
            }
        )
        while chunk := await asyncio.to_thread(response.read1, 65536):
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})


def _run_function(name: str, body: bytes) -> tuple[int, bytes]:
    name = unquote(name).split(":function:")[-1].split(":")[0]
    with _post(f"{PORTAL_URL}/internal/functions/{name}", body, {}, 900) as response:
        return response.status, response.read()


async def application(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        await ministack.app(scope, receive, send)
        return
    if scope["type"] != "http":
        return
    if scope["path"] == "/_ministack/health":
        await _reply(send, 200, b'{"status": "ok"}')
        return
    if not _authorized(scope):
        await _reply(send, 403, b'{"message": "this local service needs its private key"}')
        return
    raw_path = (scope.get("raw_path") or scope["path"].encode()).split(b"?")[0].decode("latin-1")
    if scope["method"] == "POST" and _INVOKE_AGENT.match(raw_path):
        await _invoke_agent(scope, receive, send)
    elif scope["method"] == "POST" and (found := _INVOKE_LAMBDA.match(raw_path)):
        try:
            status, body = await asyncio.to_thread(
                _run_function, found.group(1), await _body(receive)
            )
        except OSError as error:
            status, body = 502, json.dumps({"message": str(error)}).encode()
        await _reply(send, status, body)
    else:
        await ministack.app(scope, receive, send)


def _fire(target: dict, event: dict, rule: dict, **_: object) -> None:
    """One due schedule: run its function with the schedule's input, as EventBridge Scheduler does."""
    once = scheduler._at_time_epoch(rule.get("ScheduleExpression", ""))
    due = datetime.fromtimestamp(
        once if once is not None else event["Time"] // 60 * 60, tz=timezone.utc
    )
    body = (target.get("Input") or "{}").replace(SCHEDULED_TIME, due.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def run() -> None:
        for attempt in range(6):  # the portal may still be starting
            try:
                status, _body = _run_function(target["Arn"], body.encode())
                logger.info("schedule %s fired: %s", rule.get("Name"), status)
                return
            except OSError:
                time.sleep(5 * (attempt + 1))
        logger.error("schedule %s could not run: the portal is not answering", rule.get("Name"))

    threading.Thread(target=run, name="schedule-fire", daemon=True).start()


async def _save_regularly() -> None:
    while True:
        await asyncio.sleep(SAVE_SECONDS)
        try:
            persistence.save_all(ministack._build_persistence_save_dict())
        except Exception:  # noqa: BLE001 - the next pass tries again
            logger.exception("saving local data failed")


async def main() -> None:
    config = Config()
    config.bind = [f"127.0.0.1:{os.environ['LOCAL_EMULATOR_PORT']}"]
    config.keep_alive_timeout = 75
    config.loglevel = "WARNING"
    saver = asyncio.create_task(_save_regularly())
    try:
        await serve(application, config)
    finally:
        saver.cancel()


if __name__ == "__main__":
    logging.getLogger("ministack").setLevel(logging.WARNING)
    eventbridge._invoke_target = _fire
    asyncio.run(main())
