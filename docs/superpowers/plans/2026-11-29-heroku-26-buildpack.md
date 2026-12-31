# Heroku-26 buildpack deploy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `heroku-26` buildpack deploys use `backend/` manifests directly, with no duplicated dependency files at the repository root.

**Architecture:** Root `pyproject.toml` and `uv.lock` become git symlinks into `backend/`, so Heroku's root-only uv build reads the same lockfile the backend already uses. `heroku.yml` is removed and `app.json` declares the buildpack stack; docs describe the buildpack flow.

**Tech Stack:** Heroku-26 classic stack, `heroku/python` buildpack, uv 0.13.5, Python 3.15.2, FastAPI/uvicorn.

**Spec:** `docs/superpowers/specs/2026-11-29-heroku-26-buildpack-design.md`

## Global Constraints

- Heroku uv build runs `uv sync --locked --no-default-groups` from the repository root.
- Root manifests must stay at root; only their content source changes.
- `.python-version` content stays exactly `3.15.2`.
- `Procfile` web command stays exactly `cd backend && uvicorn backend.webapp.main:app --host 0.0.0.0 --port $PORT --workers 1 --loop uvloop --http httptools --no-server-header --no-date-header`.
- No source move, no new buildpack, no Docker/Render/Railway/Koyeb/frontend changes.

## Review Focus

- Heroku slug compiler symlink handling — only a real `git push heroku main` proves it; verify git records mode `120000` before pushing.
- `.slugignore` excluding a symlink target — verify it does not ignore `backend/pyproject.toml`, `backend/uv.lock`, or `.python-version`.
- Wrong stack on Review Apps / Heroku Button — verify `app.json` declares `heroku-26`, not `container`.
- Stale docs sending users down the container path — verify no remaining `heroku.yml` or `stack:set container` instructions in README and Heroku guide.
- Python pin mismatch — verify root `.python-version` still equals `3.15.2`, which Heroku's buildpack lists as the latest 3.15 patch.

---

### Task 1: Replace duplicated manifests with symlinks and switch Heroku config to the buildpack stack

**Files:**
- Modify: `pyproject.toml` (replace with symlink)
- Modify: `uv.lock` (replace with symlink)
- Delete: `heroku.yml`
- Modify: `app.json` (`stack` value)

**Interfaces:**
- Consumes: `backend/pyproject.toml`, `backend/uv.lock`, `.python-version`, `Procfile` (unchanged).
- Produces: root manifests that resolve to `backend/` files; `app.json` stack `heroku-26`.

- [ ] **Step 1: Replace both root manifests with git symlinks**

Run from the repository root:

```bash
rm pyproject.toml uv.lock
ln -s backend/pyproject.toml pyproject.toml
ln -s backend/uv.lock uv.lock
```

Expected: `readlink pyproject.toml` prints `backend/pyproject.toml`; `readlink uv.lock` prints `backend/uv.lock`.

- [ ] **Step 2: Verify git records symlinks, not regular files**

Run: `git ls-files -s pyproject.toml uv.lock`
Expected: both lines start with mode `120000`.

- [ ] **Step 3: Verify the Heroku uv build command resolves through the symlinks**

Run from the repository root:

```bash
UV_PROJECT_ENVIRONMENT=/tmp/opencode/heroku-plan-venv UV_NO_MANAGED_PYTHON=1 UV_PYTHON_DOWNLOADS=never uv sync --locked --no-default-groups --dry-run
```

Expected: output contains `Resolved 41 packages` and `Would install 32 packages`, no lockfile drift error.

- [ ] **Step 4: Verify `.slugignore` keeps the symlink targets and Python pin**

Run: `grep -nE 'pyproject|uv\.lock|python-version' .slugignore`
Expected: no matches (those paths must not be ignored).
Then run: `cat .python-version`
Expected: `3.15.2`.

- [ ] **Step 5: Delete the container-stack manifest and update the app stack**

Run: `rm heroku.yml`
Then edit `app.json`: change `"stack": "container"` to `"stack": "heroku-26"`.
Expected: `grep '"stack"' app.json` prints `"stack": "heroku-26",`; `test ! -e heroku.yml` succeeds.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock heroku.yml app.json
git commit -m "chore(deploy): use heroku-26 buildpack with symlinked manifests"
```

### Task 2: Update deployment docs to the buildpack flow

**Files:**
- Modify: `docs/deployment/heroku.md`
- Modify: `README.md` (lines 21, 136, 600)

**Interfaces:**
- Consumes: outputs of Task 1 — stack `heroku-26`, no `heroku.yml`, symlinked root manifests.
- Produces: docs that describe only the buildpack deploy path.

- [ ] **Step 1: Rewrite `docs/deployment/heroku.md` for the buildpack stack**

Replace the intro and sections 1 and 3 with this flow:

```markdown
Heroku runs the backend with the `heroku/python` buildpack on the `heroku-26` stack.
The buildpack installs dependencies from the root `pyproject.toml` and `uv.lock`,
which are symlinks to the files in `backend/`. Start the app with the `Procfile`.
```

```bash
heroku create your-app-name --stack heroku-26
# For an existing app:
heroku stack:set heroku-26
```

```bash
git push heroku main
```

Expected: the guide states Heroku installs via `uv sync --locked --no-default-groups`, notes that root manifests are symlinks into `backend/`, and no longer mentions `heroku.yml` or `stack:set container`.

- [ ] **Step 2: Fix the troubleshooting table**

In `docs/deployment/heroku.md`, replace the `ModuleNotFoundError on build` row's fix with: check that the `Procfile` still runs from `backend/` and that root manifests still resolve into `backend/`. Keep the other rows unchanged.

- [ ] **Step 3: Update README mentions**

- Line 21 table: replace `heroku.yml` with `Procfile` and describe Heroku as buildpack-based.
- Line 136 tree: replace `heroku.yml # Heroku container deploy config` with `Procfile # Heroku buildpack web process`.
- Line 600 table: change Heroku row from `Container-based app hosting | Uses heroku.yml` to `Buildpack-based app hosting on heroku-26 | Uses Procfile`.

Expected: `grep -n 'heroku.yml\|stack:set container\|Container-based app hosting' README.md docs/deployment/heroku.md` produces no output.

- [ ] **Step 4: Commit**

```bash
git add docs/deployment/heroku.md README.md
git commit -m "docs(deploy): document heroku-26 buildpack flow"
```
