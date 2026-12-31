# Deployment

## Backend (Heroku)

The backend runs on Heroku app **`pumpkinpie`** (`heroku/python` buildpack).

- Guide: [heroku.md](heroku.md)
- Process: `Procfile`
- Config vars: `../../backend/.env.example` and `../../app.json`

The backend must run as a persistent process (Telegram bots + background workers + MongoDB). Run exactly **1 web dyno worker process** (`--workers 1`).

## Frontend (Cloudflare Pages)

Frontend is deployed separately from:

- https://github.com/bisug/seal-your-waifu-frontend

Cloudflare Pages serves the static Mini App. Set backend `WEB_APP_URL` to the Pages URL.

## Required config

Minimum:

| Variable | Purpose |
| --- | --- |
| `TOKEN` | Main Telegram bot token |
| `SUB_TOKEN` | Game bot token |
| `API_ID` / `API_HASH` | Telegram API credentials |
| `MONGO_URL` | MongoDB connection string |
| `OWNER_ID` | Owner Telegram user ID |
| `WEB_APP_URL` | Public HTTPS frontend URL |

Also set `API_VERSION_PREFIX` to match frontend `API_PREFIX` (default `v1_7b82`).

## After deploy

1. Check `GET /healthz` returns ok.
2. Check `GET /readyz` returns ready/degraded status.
3. Confirm frontend `assets/config.js` points to the Heroku backend URL and correct `API_PREFIX`.
4. Set the Mini App URL in BotFather to the Cloudflare Pages URL.
5. Watch Heroku logs for MongoDB connect, bot startup, and command sync.
