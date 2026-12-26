# Strandly on this computer

The web portal, chat, attachments, schedules, memory and GitHub mentions, with no AWS account. The only outside service it needs is the Anthropic API. AWS is replaced by a local emulator, and nothing outside this folder is changed, so updates from Strands merge cleanly.

## Use it

You need git, Docker, [uv](https://docs.astral.sh/uv/) and Node with npm. Run everything from this folder (`strands-factory/local`).

1. Store your Anthropic API key once. The command asks for the key without showing it:

       security add-generic-password -U -a "$USER" -s strands-factory-anthropic -w

   That is for macOS. On Linux, set `ANTHROPIC_API_KEY` in the shell that runs `start.sh`.

2. Start Docker (OrbStack or Docker Desktop), then run `bash start.sh`.
3. Open the link it prints. The link signs that browser in, so keep it private.

Ctrl-C saves and stops everything. Schedules only run while it is running. A run missed while it was off happens once at the next start, if it isn't too old.

`python3 chat.py` chats from a terminal instead.

## GitHub mentions (off until you do this)

1. In `settings.env`, set `OWNER_GITHUB` (your login), `STRANDLY_ALLOWED_OWNERS` (accounts or `owner/repo` it may write to) and `STRANDLY_MENTION_HANDLE` (the login the token belongs to).
2. Store that account's token: `security add-generic-password -U -a "$USER" -s strands-factory-github -w`
3. Restart. It checks for mentions every 5 minutes, and only yours start a run.

GitHub doesn't notify an account about its own comments, so mentions need a second GitHub account for Strandly.

The Today, Issues and PRs pages use a separate token that you paste in the portal's Settings. It stays in that browser.

## What differs from the AWS version

- AWS services are stood in for by MiniStack. Nothing here can reach a real AWS account.
- Memory is learned by small Claude Haiku calls about 10 minutes after a chat goes quiet. Recall matches words, not meaning. `MEMORY_LEARNING=off` stops it.
- Voice input isn't available, because it needs Amazon Transcribe. Slack isn't set up.
- All chats share one Docker container, each in its own folder under `workspace/chats`.
- A crash or power loss can lose about the last 20 seconds of history.

## Where things are

- `state/`: chats, schedules, memory and logs (`state/logs`). Back this folder up.
- `workspace/`: files Strandly works on, the only folder its commands can see.
- `services/`: the code that connects the pieces.
- `settings.env`: your settings, copied from `settings.example.env` at the first start.

Git ignores `state/`, `workspace/` and `settings.env`. `git clean -x` would delete them, so don't run it here.

## Get new Strands features

Stop Strandly, then:

    git fetch https://github.com/strands-agents/devtools main
    git merge FETCH_HEAD
    uv sync --locked --all-extras --project ..
    (cd ../dashboard/web-next && npm ci && npm run build)
    bash start.sh

If the sandbox's Dockerfile changed, remove the `strands-factory-sandbox` container and the `strands-factory-sandbox:local` image first; `start.sh` rebuilds them and `workspace/` is kept.
