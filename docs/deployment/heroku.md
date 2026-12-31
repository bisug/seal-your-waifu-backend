# Deploying Backend to Heroku (pumpkinpie)

Heroku runs the backend with the `heroku/python` buildpack.
The repo includes root `pyproject.toml` and `uv.lock` (same as `backend/`) so buildpack detection works. The app starts from `Procfile`.

This backend runs FastAPI API, background workers, and Telegram bots. Run **one** web dyno/process only.

Frontend is deployed separately on Cloudflare Pages: https://github.com/bisug/seal-your-waifu-frontend

## Requirements

- Heroku CLI (`heroku --version`)
- Access to Heroku app `pumpkinpie`
- MongoDB URI
- Telegram credentials/tokens

## 1. Connect app

```bash
heroku git:remote -a pumpkinpie
```

## 2. Set config vars

Never commit `.env`. Set config vars in Heroku:

```bash
heroku config:set -a pumpkinpie \
  TOKEN=... \
  SUB_TOKEN=... \
  API_ID=... \
  API_HASH=... \
  MONGO_URL=... \
  OWNER_ID=... \
  WEB_APP_URL=https://<your-cloudflare-pages-domain> \
  MINI_APP_SHORT_NAME=app \
  API_VERSION_PREFIX=v1_7b82 \
  LOG_LEVEL=INFO \
  LOG_FORMAT=json \
  LOG_FILE_ENABLED=false
```

You can also set vars in Heroku Dashboard -> Settings -> Config Vars.

`WEB_APP_URL` must be the public HTTPS Cloudflare Pages URL of the frontend.

## 3. Deploy

```bash
git push heroku main
```

Procfile:

```text
web: cd backend && uvicorn backend.webapp.main:app --host 0.0.0.0 --port $PORT --workers 1 --loop uvloop --http httptools --no-server-header --no-date-header
```

## 4. Verify

```bash
heroku logs --tail -a pumpkinpie
```

Check:

- `GET https://<pumpkinpie-domain>/healthz` -> `{"status":"ok"}`
- `GET https://<pumpkinpie-domain>/readyz` -> status/checks

## 5. Connect frontend

- Deploy frontend repo on Cloudflare Pages.
- Set frontend `assets/config.js` `API_BASE` to the pumpkinpie backend URL.
- Keep `API_PREFIX` equal to backend `API_VERSION_PREFIX`.
- Set BotFather Mini App URL to the Cloudflare Pages URL.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Build fails to detect Python | Ensure root `pyproject.toml` and `uv.lock` exist (they do). |
| Bot duplicate replies/updates | Scale to one web dyno and keep `--workers 1`. |
| Mongo errors on startup | Verify `MONGO_URL` and Atlas network access. |
| Mini App auth/CORS fails | Verify `WEB_APP_URL` exactly matches Cloudflare Pages origin (https). |
| Frontend calls wrong API | Verify frontend `API_BASE` and `API_PREFIX`. |
| `/readyz` degraded | Check Heroku logs; endpoint is intentionally minimal. |
