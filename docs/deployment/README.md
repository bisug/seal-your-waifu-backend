# Deployment

## Backend on Heroku

The backend deploys to Heroku with the `heroku/python` buildpack on the
`heroku-26` stack. See the [Heroku guide](heroku.md) for the full flow.

The backend must run on a persistent host: it starts Telegram clients, background
workers, and a MongoDB connection. Run exactly **one** web worker per bot token.
Multiple workers start duplicate Telegram clients.

For local runs, build `backend/Dockerfile` from the `backend/` context with
`docker build -t seal-bot:local backend`, or use `backend/compose.yaml`. That image
is API-only.

## Frontend

The Mini App is a dependency-free static site under `frontend/`. Publish the files
as-is; no build step is required. Set `API_BASE` and `API_PREFIX` in
`frontend/assets/config.js` to the backend origin and `API_VERSION_PREFIX`, then set
backend `WEB_APP_URL` to the frontend origin and use that URL in BotFather.

## Environment variables

Runtime variables are set in Heroku Config Vars — never commit them. `TOKEN`,
`SUB_TOKEN`, `API_ID`, `API_HASH`, `MONGO_URL`, `OWNER_ID`, and `WEB_APP_URL` need
explicit values. The others have defaults in `backend/config.py` unless noted.

| Variable | Description |
| --- | --- |
| `TOKEN` | Main bot token from BotFather |
| `SUB_TOKEN` | Secondary game-bot token |
| `API_ID` / `API_HASH` | From my.telegram.org |
| `MONGO_URL` | MongoDB connection string |
| `OWNER_ID` | Your Telegram user id |
| `SUDO_USERS` | Comma-separated Telegram ids |
| `MAIN_GROUP_ID` / `GALLERY_CHANNEL_ID` / `LOG_GROUP_ID` | Channel/group ids |
| `SUPPORT_CHAT` / `UPDATE_CHAT` | Chat handles |
| `PHOTO_URL` | Public bot photo URL |
| `IMGBB_API_KEY` | imgbb key for uploads |
| `WEB_APP_URL` | Public HTTPS origin of your frontend (the Mini App) |
| `MINI_APP_SHORT_NAME` | Short name set in BotFather |
| `API_VERSION_PREFIX` | Must equal `API_PREFIX` in `frontend/assets/config.js` |
| `LOG_LEVEL` | `INFO` |
| `LOG_FORMAT` | `json` |
| `LOG_FILE_ENABLED` | `false` in containers (no writable volume guarantees) |

### Copy-ready env template

```env
TOKEN=
SUB_TOKEN=
API_ID=
API_HASH=
MONGO_URL=
OWNER_ID=
SUDO_USERS=
MAIN_GROUP_ID=
GALLERY_CHANNEL_ID=
LOG_GROUP_ID=
SUPPORT_CHAT=
UPDATE_CHAT=
PHOTO_URL=
IMGBB_API_KEY=
WEB_APP_URL=
MINI_APP_SHORT_NAME=app
API_VERSION_PREFIX=v1_7b82
LOG_LEVEL=INFO
LOG_FORMAT=json
LOG_FILE_ENABLED=false
```

## After the backend is reachable

1. Confirm `/healthz` and `/readyz`.
2. Set the same Mini App URL in BotFather as `WEB_APP_URL`.
3. Redeploy the frontend after changing `API_BASE` or `API_PREFIX`.
4. Watch startup logs for MongoDB, cache, command sync, and bot menu setup.
