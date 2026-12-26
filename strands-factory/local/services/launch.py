"""Start Strandly on this computer and keep it running until Ctrl-C. Called by start.sh."""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STATE = ROOT / "state"
SOURCE = Path(os.environ["FACTORY_SOURCE"]).resolve()
PYTHON = str(SOURCE / ".venv" / "bin" / "python")
EMULATOR_PYTHON = str(ROOT / ".emulator" / "bin" / "python")
REGION = "us-west-2"
ACCOUNT = "000000000000"
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def _identity() -> dict[str, str]:
    """This installation's private key and owner id, created once and readable only by you."""
    path = STATE / "local.json"
    if not path.exists():
        data = {
            "key": secrets.token_urlsafe(32),
            "access_key": "LOCAL" + secrets.token_hex(16).upper(),
            "owner": str(uuid.uuid4()),
        }
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump(data, file)
    return json.loads(path.read_text())


def _environment(identity: dict[str, str], ports: dict[str, int]) -> dict[str, str]:
    # Nothing here may reach a real AWS account: no profile, no real credentials, one local endpoint.
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    function = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function"
    pool = f"{REGION}_local"
    url = {name: f"http://127.0.0.1:{port}" for name, port in ports.items()}
    env.update(
        {
            "AWS_ENDPOINT_URL": url["emulator"],
            "AWS_REGION": REGION,
            "AWS_DEFAULT_REGION": REGION,
            "AWS_ACCESS_KEY_ID": identity["access_key"],
            "AWS_SECRET_ACCESS_KEY": "local",
            "AWS_CONFIG_FILE": "/dev/null",
            "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
            "AWS_EC2_METADATA_DISABLED": "true",
            "NO_PROXY": ",".join(filter(None, [env.get("NO_PROXY"), "127.0.0.1,localhost"])),
            "LOCAL_KEY": identity["key"],
            "LOCAL_OWNER_SUB": identity["owner"],
            "LOCAL_STATE": str(STATE),
            "LOCAL_SOURCE": str(SOURCE),
            "LOCAL_AGENT_PORT": str(ports["agent"]),
            "LOCAL_PORTAL_PORT": str(ports["portal"]),
            "LOCAL_EMULATOR_PORT": str(ports["emulator"]),
            "LOCAL_AGENT_URL": url["agent"],
            "LOCAL_PORTAL_URL": url["portal"],
            "STRANDLY_RUNTIME_ARN": f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:runtime/strandly-local",
            "STRANDLY_RUN_LEDGER_TABLE": "strandly-runs",
            "RUN_LEDGER_TABLE": "strandly-runs",
            "STRANDLY_WORK_PRODUCT_TABLE": "strandly-work-products",
            "STRANDLY_PEOPLE_TABLE": "strandly-people",
            "STRANDLY_SCHEDULES_TABLE": "strandly-schedules",
            "STRANDLY_DEDUP_TABLE": "strandly-dedup",
            "STRANDLY_MENTION_LOG_TABLE": "strandly-mentions",
            "STRANDLY_SESSION_BUCKET": "strandly-sessions",
            "STRANDLY_UPLOAD_KMS_KEY": "local",
            "STRANDLY_SCHEDULES_GROUP": "strandly-jobs",
            "STRANDLY_SCHEDULES_ENABLED": "true",
            "STRANDLY_SCHEDULES_TARGET_ARN": f"{function}:invoker",
            "STRANDLY_SCHEDULES_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/local",
            "STRANDLY_CHECK_RUNNER_ARN": f"{function}:check-runner",
            "COGNITO_USER_POOL_ID": pool,
            "COGNITO_ISSUER": f"https://cognito-idp.{REGION}.amazonaws.com/{pool}",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


class Services:
    def __init__(self) -> None:
        self.running: list[tuple[str, subprocess.Popen[bytes]]] = []

    def start(self, name: str, python: str, env: dict[str, str]) -> None:
        log = open(STATE / "logs" / f"{name}.log", "ab")  # noqa: SIM115 - the child keeps it
        # Its own process group, so Ctrl-C reaches only this launcher, which stops them in order.
        process = subprocess.Popen(
            [python, str(HERE / f"{name}.py")],
            cwd=STATE,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.close()
        self.running.append((name, process))

    def wait_for(self, name: str, url: str, seconds: int = 120) -> None:
        process = dict(self.running)[name]
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and process.poll() is None:
            try:
                _open(url, timeout=2).close()
                return
            except urllib.error.HTTPError:
                return  # it answered
            except OSError:
                time.sleep(0.3)
        raise SystemExit(f"{name} did not start. Its log is {STATE / 'logs' / (name + '.log')}")

    def stopped(self) -> str | None:
        return next((name for name, process in self.running if process.poll() is not None), None)

    def stop(self) -> None:
        # Newest first: the agent and portal write their last records before the storage stops.
        for name, process in reversed(self.running):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(30)
                except subprocess.TimeoutExpired:
                    print(f"{name} did not stop in time; ending it.", file=sys.stderr)
                    process.kill()
                    process.wait()


def _free(ports: dict[str, int]) -> None:
    import socket

    for name, port in ports.items():
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise SystemExit(
                    f"Port {port} ({name}) is in use. Is Strandly already running? "
                    f"Otherwise change {name.upper()}_PORT in settings.env."
                )


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("No Anthropic API key found. See README.md, step 1.")
    if os.environ.get("STRANDLY_GITHUB_TOKEN") and not os.environ.get(
        "STRANDLY_ALLOWED_OWNERS", ""
    ).strip(" ,"):
        # Upstream would fall back to the Strands organizations' repositories.
        raise SystemExit(
            "A GitHub token is set, so STRANDLY_ALLOWED_OWNERS must name your account in settings.env."
        )
    ports = {
        name: int(os.environ.get(f"{name.upper()}_PORT") or default)
        for name, default in (("emulator", 4566), ("agent", 8080), ("portal", 5180))
    }
    _free(ports)
    (STATE / "logs").mkdir(parents=True, exist_ok=True)
    STATE.chmod(0o700)
    identity = _identity()
    env = _environment(identity, ports)

    services = Services()
    try:
        storage = {
            k: v
            for k, v in env.items()
            if not k.startswith("ANTHROPIC_") and "TOKEN" not in k and k != "AWS_ENDPOINT_URL"
        }
        storage.update(
            {
                "GATEWAY_PORT": str(ports["emulator"]),
                "BIND_HOST": "127.0.0.1",
                "MINISTACK_REGION": REGION,
                "MINISTACK_HOST": "127.0.0.1",
                "PERSIST_STATE": "1",
                "STATE_DIR": str(STATE / "aws"),
                "S3_PERSIST": "1",
                "S3_DATA_DIR": str(STATE / "files"),
                "LOG_LEVEL": "WARNING",
            }
        )
        services.start("emulator", EMULATOR_PYTHON, storage)
        services.wait_for("emulator", f"http://127.0.0.1:{ports['emulator']}/_ministack/health")
        if subprocess.run([PYTHON, str(HERE / "provision.py")], env=env, cwd=STATE).returncode:
            raise SystemExit("Setting up the local storage failed (see above).")
        env["AGENTCORE_MEMORY_ID"] = (STATE / "memory-id").read_text().strip()
        services.start("portal", PYTHON, env)
        services.start("agent", PYTHON, env)
        services.wait_for("portal", f"http://127.0.0.1:{ports['portal']}/")
        services.wait_for("agent", f"http://127.0.0.1:{ports['agent']}/ping")
        link = f"http://127.0.0.1:{ports['portal']}/?key={identity['key']}"
        print(
            f"\nStrandly is running. Open it here (keep this link private):\n\n  {link}\n\nCtrl-C stops it."
        )
        if os.environ.get("OPEN_BROWSER", "on") == "on":
            webbrowser.open(link)
        while (gone := services.stopped()) is None:
            time.sleep(1)
        raise SystemExit(
            f"{gone} stopped unexpectedly. Its log is {STATE / 'logs' / (gone + '.log')}"
        )
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print("\nSaving and stopping…")
        services.stop()


if __name__ == "__main__":
    main()
