#!/usr/bin/env bash
# Run Strandly on this computer: web portal, chat, schedules and memory, without an AWS account.
#   bash start.sh     then open the link it prints
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export FACTORY_SOURCE="${FACTORY_SOURCE:-$(dirname "$HERE")}"
IMAGE="${FACTORY_IMAGE:-strands-factory-sandbox:local}"
CONTAINER="${FACTORY_CONTAINER:-strands-factory-sandbox}"
WEB="$FACTORY_SOURCE/dashboard/web-next"

# Only the tokens stored for Strandly are used, never ones your shell happens to have.
unset GITHUB_TOKEN PAT_TOKEN STRANDLY_GITHUB_TOKEN
[ -f "$HERE/settings.env" ] || cp "$HERE/settings.example.env" "$HERE/settings.env"
set -a; . "$HERE/settings.env"; set +a
keychain() { command -v security >/dev/null && security find-generic-password -s "$1" -w 2>/dev/null || true; }
key="$(keychain strands-factory-anthropic)"; [ -z "$key" ] || export ANTHROPIC_API_KEY="$key"
token="$(keychain strands-factory-github)"; [ -z "$token" ] || export STRANDLY_GITHUB_TOKEN="$token"

docker info >/dev/null 2>&1 || { echo "Docker isn't running. Start OrbStack or Docker Desktop first." >&2; exit 1; }
[ -x "$FACTORY_SOURCE/.venv/bin/strands-factory" ] || (cd "$FACTORY_SOURCE" && uv sync --locked --all-extras)
[ -x "$HERE/.emulator/bin/ministack" ] || {
  uv venv --quiet --python 3.13 "$HERE/.emulator"
  uv pip install --quiet --python "$HERE/.emulator/bin/python" ministack==1.6.4
}
[ -f "$WEB/dist/index.html" ] || (cd "$WEB" && npm ci && npm run build)
docker image inspect "$IMAGE" >/dev/null 2>&1 || \
  docker build -t "$IMAGE" -f "$FACTORY_SOURCE/sandbox/Dockerfile.sandbox" "$FACTORY_SOURCE/sandbox"

mkdir -p "$HERE/workspace" "$HERE/state"
if ! docker container inspect "$CONTAINER" >/dev/null 2>&1; then
  # Only workspace/ is shared with the container. No credentials are passed in.
  docker create --name "$CONTAINER" --init --entrypoint sleep \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$HERE/workspace:/mnt/workspace" -w /mnt/workspace "$IMAGE" infinity >/dev/null
fi
docker start "$CONTAINER" >/dev/null
export STRANDLY_LOCAL_DOCKER_CONTAINER="$CONTAINER"

exec "$FACTORY_SOURCE/.venv/bin/python" "$HERE/services/launch.py"
