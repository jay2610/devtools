# Strandly's portal, agent and AWS emulator in one image. Built by compose.yaml, from strands-factory/.
FROM node:22-bookworm-slim AS web
WORKDIR /web/dashboard/web-next
COPY dashboard/web-next/package.json dashboard/web-next/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY dashboard /web/dashboard
RUN npm run build

# The full image, not slim: it already has the ssh client that reaches the sandbox, and git.
FROM python:3.13-bookworm
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN pip install --quiet --no-cache-dir --root-user-action=ignore uv==0.13.4 \
    && uv venv --quiet local/.emulator \
    && uv pip install --quiet --no-cache --python local/.emulator/bin/python ministack==1.6.4
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --all-extras --no-dev --no-install-workspace --no-cache
COPY . .
RUN uv sync --locked --all-extras --no-dev --no-cache
COPY --from=web /web/dashboard/web-next/dist dashboard/web-next/dist
ENV PATH=/app/.venv/bin:$PATH FACTORY_SOURCE=/app
# Not root. Compose mounts local/state here and shares /sandbox-key with the sandbox.
RUN useradd --create-home --uid 1000 strandly \
    && mkdir -p local/state /sandbox-key \
    && chown strandly:strandly local/state /sandbox-key
USER strandly
CMD ["python", "local/services/launch.py"]
