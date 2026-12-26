"""The Strands Factory agent on this computer, with the few settings its source fixes for AWS changed.

Nothing in the upstream checkout is edited: the overrides are applied in this process only.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import logging
import os
import posixpath
import shlex
import subprocess
import threading
import urllib.request
from typing import Any

from strands.sandbox.ssh import SshSandbox
from strands.sandbox.types import StreamChunk

import strandly.core.agent as agent_module
import strandly.core.constants as constants

FAST_MODEL = "anthropic/claude-haiku-5-5"
ADVANCED_MODEL = "anthropic/claude-fable-5-2"
WORKSPACE = "/mnt/workspace"
logger = logging.getLogger("strandly.local.agent")
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


class LocalSandbox(SshSandbox):
    """The sandbox container, with one working folder per chat and support for attachments."""

    def __init__(self, session_key: str | None) -> None:
        name = (
            hashlib.sha256(session_key.encode()).hexdigest()[:16] if session_key else "no-session"
        )
        super().__init__(
            "sandbox@sandbox",
            port=2222,
            working_dir=f"{WORKSPACE}/chats/{name}",
            identity_file=os.path.join(os.environ["LOCAL_STATE"], "sandbox_key"),
            ssh_options=["ConnectTimeout=20"],
            # A rebuilt sandbox has a new host key. Only its container answers to this name.
            allow_unknown_hosts=True,
        )
        self._ready = False
        self._lock = threading.Lock()
        self._downloads: list[concurrent.futures.Future[dict[str, str]]] = []

    def _ssh(self, command: str, data: bytes = b"") -> None:
        done = subprocess.run(
            ["ssh", "-i", str(self._identity_file), "-p", str(self._port)]
            + ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "LogLevel=ERROR"]
            + ["-o", "ConnectTimeout=20", self.host, command],
            input=data,
            capture_output=True,
            timeout=300,
        )
        if done.returncode:
            reason = done.stderr.decode(errors="replace").strip()[:300]
            raise RuntimeError(reason or "the sandbox did not answer")

    def start_downloads(
        self, files: list[dict[str, Any]]
    ) -> concurrent.futures.Future[dict[str, str]]:
        """Copy attachments in. The container holds no key, so this process reads them and pipes them over."""
        future: concurrent.futures.Future[dict[str, str]] = concurrent.futures.Future()

        def run() -> None:
            results = {}
            for file in files:
                try:
                    with _open(file["url"], timeout=120) as response:
                        data = response.read()
                    if len(data) != file["size"]:
                        raise ValueError(f"{len(data)} bytes arrived, not {file['size']}")
                    path = file["path"]
                    folder = shlex.quote(posixpath.dirname(path))
                    self._ssh(f"mkdir -p {folder} && cat > {shlex.quote(path)}", data)
                    results[file["path"]] = "ok"
                except Exception as error:  # noqa: BLE001 - told to the model with the next command
                    logger.warning("attachment %s was not copied: %s", file["name"], error)
                    results[file["path"]] = f"{file['name']}: {error}"
            future.set_result(results)

        with self._lock:
            self._downloads.append(future)
        threading.Thread(target=run, name="attachments", daemon=True).start()
        return future

    async def execute_streaming(self, command: str, **kwargs: Any):
        import asyncio

        if not self._ready:
            await asyncio.to_thread(self._ssh, f"mkdir -p {shlex.quote(str(self.working_dir))}")
            self._ready = True
        with self._lock:
            pending, self._downloads = self._downloads, []
        for future in pending:
            for reason in (await asyncio.wrap_future(future)).values():
                if reason != "ok":
                    yield StreamChunk(
                        data=f"[an attached file did not arrive: {reason}]\n", stream_type="stderr"
                    )
        async for chunk in super().execute_streaming(command, **kwargs):
            yield chunk


def _build_sandbox(config: Any, ctx: Any = None) -> LocalSandbox:
    key = (ctx.session_key or ctx.session_id) if ctx else None
    return LocalSandbox(key)


class RequireKey:
    """Only this installation's own processes may talk to the agent."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"] != "/ping":
            presented = next((v for k, v in scope["headers"] if k == b"x-local-key"), b"")
            if not hmac.compare_digest(presented, os.environ["LOCAL_KEY"].encode()):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": b"the local agent needs its private key\n",
                    }
                )
                return
        await self.app(scope, receive, send)


def main() -> None:
    # Subagent tiers and the web page summarizer name Bedrock models upstream.
    constants.MODEL_TIERS["fast"] = (FAST_MODEL, constants.MODEL_TIERS["fast"][1])
    constants.MODEL_TIERS["advanced"] = (ADVANCED_MODEL, constants.MODEL_TIERS["advanced"][1])
    agent_module.WEB_FETCH_MODEL = FAST_MODEL
    agent_module.build_sandbox = _build_sandbox

    from strandly.core.config import Config
    from strandly.serve.agentcore_app import build_app

    app = build_app(Config.load())
    app.add_middleware(RequireKey)
    app.run(host="127.0.0.1", port=int(os.environ["LOCAL_AGENT_PORT"]))


if __name__ == "__main__":
    main()
