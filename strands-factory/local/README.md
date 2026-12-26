# Strandly on this computer

The web portal, chat, attachments, schedules, memory and GitHub mentions, in Docker and with no AWS account. The only outside service it needs is the Anthropic API. AWS is replaced by a local emulator, and nothing outside this folder is changed, so updates from Strands should merge cleanly.

## Use it

You need git and Docker with Compose (OrbStack or Docker Desktop). Run everything from this folder (`strands-factory/local`).

1. Run `cp .env.example .env`, open `.env` in an editor and fill in `ANTHROPIC_API_KEY`. Git ignores this file, and it is not copied into the images.
2. Run `docker compose up -d --build`. The first build downloads several gigabytes; later ones reuse it.
3. Run `docker compose logs app` and open the link it shows. The link signs that browser in, so keep it private.

| To | Run |
| --- | --- |
| Stop it | `docker compose down` |
| Start it again, or apply a change to `.env` | `docker compose up -d` |
| Chat from a terminal | `docker compose exec app python local/chat.py` |
| See errors | the files in `state/logs/` |

It starts again with Docker until you stop it. Schedules only run while it is running. A run missed while it was off happens once at the next start, if it isn't too old.

## Your data

Everything you'd want to keep is in two folders here, outside the containers. Rebuilding, updating or deleting the containers doesn't touch them.

- `state/`: chats, schedules, memory and logs. Back this folder up.
- `workspace/`: files Strandly works on, the only folder its commands can see.

Git ignores both, and `.env`. `git clean -x` would delete them, so don't run it here. On Linux, both folders must be writable by user id 1000.

## What runs

- `app`: the portal, the agent and the AWS emulator. Only the portal can be reached, and only from this computer. It holds your keys.
- `sandbox`: the project's own sandbox image, where the agent's commands run. It gets no keys. The agent reaches it over SSH, so nothing needs access to Docker itself. The image is arm64 only, so an Intel or AMD computer has to emulate it, which is slow.

## GitHub mentions (off until you do this)

1. In `.env`, set `OWNER_GITHUB` (your login), `STRANDLY_ALLOWED_OWNERS` (accounts or `owner/repo` it may write to), `STRANDLY_GITHUB_TOKEN` and `STRANDLY_MENTION_HANDLE` (the login the token belongs to).
2. Run `docker compose up -d`. It checks for mentions every 5 minutes, and only yours start a run.

GitHub doesn't notify an account about its own comments, so mentions need a second GitHub account for Strandly.

The Today, Issues and PRs pages use a separate token that you paste in the portal's Settings. It stays in that browser.

## What differs from the AWS version

- AWS services are stood in for by MiniStack. Nothing here can reach a real AWS account.
- Memory is learned by small Claude Haiku calls about 10 minutes after a chat goes quiet. Recall matches words, not meaning. `MEMORY_LEARNING=off` stops it.
- Voice input isn't available, because it needs Amazon Transcribe. Slack isn't set up.
- All chats share one sandbox, each in its own folder under `workspace/chats`.
- A crash or power loss can lose about the last 20 seconds of history.

## Get new Strands features

    git fetch https://github.com/strands-agents/devtools main
    git merge FETCH_HEAD
    docker compose up -d --build
