# Heroku-26 buildpack deploy: remove duplicated manifests

Date: 2026-11-29

## Intent

Deploy the backend to Heroku on the `heroku-26` buildpack stack without keeping a
second copy of the dependency manifests at the repository root.

## Why

The application lives in `backend/`. Heroku's Python buildpack detects and installs
from the repository root only, so a thin root `pyproject.toml` and a separate root
`uv.lock` were added. Those files duplicate `backend/pyproject.toml` and
`backend/uv.lock`, and the two lockfiles have already drifted apart.

`heroku.yml` is a container-stack file. It is ignored on `heroku-26` and contradicts
the documented deploy path. `app.json` still declares `"stack": "container"`, which
would give Review Apps, Heroku CI test apps, and Heroku Button apps the wrong stack.

## Approaches

### A. Symlink root manifests (chosen)

Replace root `pyproject.toml` and `uv.lock` with git symlinks to the files in
`backend/`. One source of truth; drift becomes structurally impossible. Verified
locally: `uv sync --locked --no-default-groups --dry-run` resolves all 41 packages
with symlinked manifests.

Tradeoff: relies on Heroku's slug compiler preserving git symlinks. Standard
behaviour, but only a real push proves it end to end.

### B. Keep copies, add a CI drift check

Retain two manifests and fail CI when their dependency lists diverge. More files and
ongoing maintenance; no reduction in duplication.

### C. Third-party monorepo buildpack

Use `heroku-buildpack-monorepo` with `APP_BASE=backend` so Heroku treats `backend/`
as the app root. Removes all root manifests but adds an external buildpack and more
configuration to maintain. Larger surface than the problem warrants.

## Changes

- `pyproject.toml` — git symlink to `backend/pyproject.toml`.
- `uv.lock` — git symlink to `backend/uv.lock`.
- `heroku.yml` — delete; container-only, unused on `heroku-26`.
- `app.json` — set `"stack": "heroku-26"`.
- `docs/deployment/heroku.md` — rewrite for the `heroku-26` buildpack flow: app
  creation, config vars, `git push heroku main`, health checks. Remove container
  stack instructions. Explain the symlinked root manifests.
- `README.md` — update the deploy summary row, project tree, and platform table so
  they no longer advertise `heroku.yml` or a container-based Heroku deploy.

## Constraints

- Heroku's uv path runs `uv sync --locked --no-default-groups` from the repository
  root. Root manifests must therefore remain at root; only their content source
  changes.
- `.python-version` stays at `3.15.2`. Heroku's buildpack lists Python 3.15.2 as the
  latest 3.15 patch, and the repo pins the same version in CI and Docker.
- `Procfile` stays as-is: `cd backend && uvicorn backend.webapp.main:app ...`.

## Non-goals

- No source code moved to the repository root.
- No new buildpack or Heroku plugin.
- No changes to Docker, Render, Railway, Koyeb, or the frontend deploy paths.
- No CI guard test: symlinks make manifest drift impossible.

## Risks

- Heroku must preserve symlinks in the slug. If it dereferences them at checkout,
  the manifests become copies again and can drift after later edits.
- Switching an existing app to the buildpack stack requires `heroku stack:set
  heroku-26` and a rebuild; the stack in `app.json` only applies to newly created
  apps.
