# Deploying Seal-Bot to Heroku

Heroku runs the backend with the `heroku/python` buildpack on the `heroku-26` stack.
The buildpack installs dependencies from the root `pyproject.toml` and `uv.lock`,
which are symlinks to the files in `backend/`. Start the app with the `Procfile`.
The backend runs the FastAPI API, background workers, and Telegram bots. The frontend
Mini App is deployed separately (e.g. on Vercel or Cloudflare Pages).

## Requirements

- A Heroku account and the [Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli) (`heroku --version`)
- A MongoDB (Atlas) connection string
- The env values from [Environment variables](README.md#environment-variables); especially `TOKEN`, `API_ID`, `API_HASH`, `MONGO_URL`.

## 1. Create the app

```bash
heroku create your-app-name --stack heroku-26
# For an existing app:
heroku stack:set heroku-26
```

## 2. Set environment variables

Never push a `.env` to Heroku. Set each value with `heroku config:set`:

```bash
heroku config:set TOKEN=REDACTED \
  SUB_TOKEN=REDACTED \
  API_ID=1234567 \
  API_HASH=REDACTED \
  MONGO_URL=REDACTED \
  OWNER_ID=123456789 \
  SUDO_USERS=123456789,987654321 \
  MAIN_GROUP_ID=-1001234567890 \
  GALLERY_CHANNEL_ID=-1001234567891 \
  LOG_GROUP_ID=-1001234567892 \
  WEB_APP_URL=https://your-mini-app.vercel.app \
  MINI_APP_SHORT_NAME=app \
  API_VERSION_PREFIX=v1_7b82 \
  LOG_LEVEL=INFO \
  LOG_FORMAT=json \
  LOG_FILE_ENABLED=false
```

Config vars can also be set in the Heroku dashboard under *Settings → Config Vars*; both work.

> `WEB_APP_URL` must be the public HTTPS origin of the Mini App (e.g. `https://your-mini-app.vercel.app` or `https://your-mini-app.pages.dev`).

## 3. Push and deploy

```bash
git push heroku main
```

Heroku detects the Python app from the root manifests, installs dependencies with
`uv sync --locked --no-default-groups`, and starts the `Procfile` web process:
`cd backend && uvicorn backend.webapp.main:app --host 0.0.0.0 --port $PORT --workers 1`.

Check the logs while the dyno boots:

```bash
heroku logs --tail
```

Confirm readiness: `/healthz` returns `{"status":"ok"}` and `/readyz` reports
`mongo`, `cache`, and `bots` status.

## 4. Attach the Mini App URL in BotFather

In BotFather, set the Mini App URL of your bot to your frontend URL
(identical to `WEB_APP_URL`, e.g. `https://your-mini-app.vercel.app`).

## 5. Uptime monitoring

Heroku no longer offers free dynos; Hobby and above stay running. Point an uptime
monitor at `/healthz` to detect restarts or crashed bots. Keep exactly one web
dyno.

## Scaling

- Heroku dynos scale by count; **do not** scale web to more than 1 worker — duplicate
  Telegram clients will fight over updates.
- Deploy frontend separately (e.g. Vercel or Cloudflare Pages) and set `WEB_APP_URL` to that URL.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Build runs on the wrong stack | Confirm `heroku stack` reports `heroku-26`; set it with `heroku stack:set heroku-26` and rebuild. |
| Dyno restarts or bot goes quiet | Check logs for a bad token, missing `MONGO_URL`, or a second dyno running the same bot. |
| `ModuleNotFoundError` on build | Check that the `Procfile` still runs from `backend/` and that the root manifests still resolve into `backend/`. |
| 404 on Mini App routes | Heroku only hosts the backend. Deploy frontend to Vercel/Cloudflare Pages and point `WEB_APP_URL` there. |

## References

- [Heroku-26 stack](https://devcenter.heroku.com/articles/heroku-26-stack)
- [Heroku `app.json` / declarative configuration](https://devcenter.heroku.com/articles/app-json-schema)
- [Heroku dynos](https://devcenter.heroku.com/articles/dyno-types)
