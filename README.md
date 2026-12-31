# Seal Your Waifu Backend

Backend for Seal Your Waifu: Telegram main bot + GameBot, FastAPI API, MongoDB, and Mini App auth/WebSocket endpoints.

Frontend repo: https://github.com/bisug/seal-your-waifu-frontend

## Stack

- Python 3.15.2+
- FastAPI + Uvicorn
- Pyrogram (Telegram bots)
- MongoDB
- In-process cache (no external cache service)

## Project layout

```text
backend/                 # Python package
  backend/               # app code (bots, webapp, services, database, modules)
  tests/                 # pytest suite
  scripts/               # maintenance scripts
  pyproject.toml         # dependencies
  uv.lock
Procfile                 # Heroku web process
app.json                 # Heroku app metadata / config vars
docs/deployment/         # deployment notes
```

## Requirements

- Python 3.15.2+
- [uv](https://docs.astral.sh/uv/)
- MongoDB connection string
- Telegram bot tokens / API credentials

## Local setup

```bash
cd backend
cp .env.example .env
uv sync --locked --group dev
```

Fill required values in `backend/.env`:

- `TOKEN` - main bot token
- `SUB_TOKEN` - game bot token
- `API_ID` / `API_HASH` - Telegram API credentials
- `MONGO_URL` - MongoDB URI
- `OWNER_ID` - owner Telegram user ID
- `WEB_APP_URL` - public HTTPS frontend URL (Cloudflare Pages)

Never commit real secrets. `.env` is ignored.

## Run locally

API + both bots:

```bash
cd backend
uv run uvicorn webapp.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Bots only:

```bash
cd backend
uv run python __main__.py
```

Important: run exactly **1** ASGI worker per bot token. Multiple workers can start duplicate Telegram clients.

## Verify

```bash
cd backend
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

Health endpoints:

- `GET /healthz` - process up
- `GET /readyz` - readiness (Mongo/bots/resource pressure)

## Deploy (Heroku)

Target app: `pumpkinpie`.

Procfile:

```text
web: cd backend && uvicorn webapp.main:app --host 0.0.0.0 --port $PORT --workers 1 --loop uvloop --http httptools --no-server-header --no-date-header
```

Deploy notes: [docs/deployment/heroku.md](docs/deployment/heroku.md)

Required config vars: see `backend/.env.example` and `app.json`.
Set `WEB_APP_URL` to the deployed Cloudflare Pages frontend URL.

## Frontend contract

Frontend must match backend config:

- Frontend `assets/config.js` `API_BASE` = backend public URL (Heroku app URL)
- Frontend `assets/config.js` `API_PREFIX` = backend `API_VERSION_PREFIX`

Current API prefix: `v1_7b82`.

## Security / ops notes

- Keep secrets in Heroku Config Vars / local `.env`, never in git.
- Keep `LOG_FILE_ENABLED=false` on Heroku unless a writable log volume exists.
- `/readyz` is a minimal readiness signal; details are logged server-side.
- Run one worker only.
- Rotate any credential that was ever exposed.

