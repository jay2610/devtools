#!/usr/bin/env python3
"""Terminal chat with a Strands Factory agent running on this computer (stdlib only).

docker compose exec app python local/chat.py                      interactive
docker compose exec app python local/chat.py -p "your message"    one message, then exit
docker compose exec app python local/chat.py -s my-session        continue a named session
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

URL = os.environ.get("FACTORY_URL", "http://127.0.0.1:8080") + "/invocations"
IDENTITY = Path(__file__).resolve().parent / "state" / "local.json"


def send(prompt: str, session: str) -> bool:
    body = json.dumps({"prompt": prompt, "sessionId": session, "stream": True}).encode()
    if not IDENTITY.exists():
        print("Strandly hasn't been started here yet. Start it first.", file=sys.stderr)
        return False
    key = json.loads(IDENTITY.read_text())["key"]
    request = urllib.request.Request(
        URL, body, {"Content-Type": "application/json", "X-Local-Key": key}
    )
    ok = True
    try:
        with urllib.request.urlopen(request) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                event = json.loads(line.removeprefix("data:"))
                kind = event.get("kind")
                if kind == "text":
                    print(event.get("text") or "", end="", flush=True)
                elif kind == "tool_start":
                    print(f"\n[{event.get('tool')}]", file=sys.stderr)
                elif kind == "error" or event.get("status") == "error" or event.get("error"):
                    ok = False
                    print(f"\nerror: {event.get('text') or event.get('error')}", file=sys.stderr)
    except urllib.error.HTTPError as error:
        print(f"error: {error.code} {error.read().decode('utf-8', 'replace')}", file=sys.stderr)
        return False
    except urllib.error.URLError as error:
        print(
            f"Can't reach the agent at {URL} ({error.reason}). Is Strandly running?",
            file=sys.stderr,
        )
        return False
    print()
    return ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-p", "--prompt")
    parser.add_argument("-s", "--session", default="local-chat")
    args = parser.parse_args()
    if args.prompt:
        return 0 if send(args.prompt, args.session) else 1
    print(f"session {args.session}, Ctrl-D to exit")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line:
            send(line, args.session)


if __name__ == "__main__":
    sys.exit(main())
