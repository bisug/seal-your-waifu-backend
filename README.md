# Seal Your Waifu Backend

FastAPI + Telegram bots + MongoDB backend for Seal Your Waifu.

## Stack
- Python 3.15+, FastAPI, Pyrogram, MongoDB
- In-process cache (no external cache service)

## Setup
```bash
cd backend
cp .env.example .env
uv sync --locked --group dev
```

Fill required env values in `backend/.env` (`TOKEN`, `SUB_TOKEN`, `API_ID`, `API_HASH`, `MONGO_URL`, `OWNER_ID`, `WEB_APP_URL`).

## Run
```bash
cd backend
uv run uvicorn backend.webapp.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Run exactly 1 worker per bot token.

## Check
```bash
cd backend
uv run ruff check .
uv run pytest -q
```

## Deploy (Heroku)
- App: `pumpkinpie`
- Procfile: `web: cd backend && uvicorn backend.webapp.main:app --host 0.0.0.0 --port $PORT --workers 1 ...`
- Set Config Vars from `backend/.env.example` / `app.json`.
- Set `WEB_APP_URL` to the frontend Cloudflare Pages URL.

## Frontend
Frontend lives in `seal-your-waifu-frontend` (Cloudflare Pages). `API_VERSION_PREFIX` must match frontend `API_PREFIX`.