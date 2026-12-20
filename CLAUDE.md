# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Arabic (RTL) quiz platform: Flask, Jinja and PostgreSQL. User-facing text is Arabic; code, comments and commits are English.

## Commands

Tests need a disposable PostgreSQL container, `quiz-test-db` (override with `TEST_DATABASE_URL`). The command that creates it is in the README under "Running checks locally".

```bash
docker start quiz-test-db
source venv/bin/activate

python -m pytest tests/ -v                                             # all tests
python -m pytest tests/test_app.py::test_logout_clears_session -v      # one test
bash scripts/check.sh               # ruff format (rewrites files), ruff check, bandit, pytest
pip-audit -r requirements.txt
docker compose up -d --build        # full site locally, needs .env (see .env.example)
```

## Workflow

- Branch from `dev`; pull requests target `dev`, never `main`. The server deploys `main` automatically.
- Commit only when asked. Never push or open pull requests: the owner does both.

## Architecture

All routes are in `app.py` (raw SQL through psycopg, no ORM). `db.py` owns the connection, the schema and content loading.

**Content pipeline.** Questions live in `content/<subject>/{info,questions}.json`, not in an admin UI. `python db.py` (the one-shot `migrate` service in `compose.yaml`) runs on every deploy: it applies `schema.sql`, then upserts all content.
- Chapters are keyed by `(subject_id, name)` and questions by `(chapter_id, text)`. Changing a chapter title or question text therefore inserts a new row, and the loader never deletes: the old row stays in existing databases.
- `answer` in the JSON is a 0-based index into `options` (2 to 4, all different); the database stores the answer's text. `unit` is ignored by the loader.
- `schema.sql` must stay safe to re-run: add changes as `IF NOT EXISTS` or repeatable `ALTER` statements.

**Special sections.** `chapters.position` carries meaning: below 90 is a real chapter, 99 is the homework section (⭐), and 100 and up are practice parts (📝). Chapter counts and "done" progress exclude positions from `SPECIAL_FROM` up, but question totals include them.

**Two database roles.** Migration runs as the admin user; the app runs as a restricted role created by `setup_app_role`: `SELECT` on content tables, `SELECT, INSERT` on `users` and `results`. A new table, or any `UPDATE`/`DELETE` in the app, needs a grant there. Tests connect as the admin, so they will not catch a missing grant.

**Quiz attempts.** Opening a quiz puts a one-time ticket in the session; submitting consumes it, saves one result and redirects to `/chapters/<id>/result`. This stops refreshes and resubmits from saving duplicates. The result page is rebuilt from option indexes in the signed session cookie, so keep session data small.

**Front end.** The CSP allows only same-origin files: no inline scripts or styles and no CDNs. JavaScript, CSS and fonts go in `static/`. The light theme overrides the `:root` tokens in `style.css`, so define new colours in both. Use `is_ltr()` in templates for text that may be fully English.

**Tests.** The `client` fixture drops and rebuilds the database for each test from `tests/content/`, not the real `content/`. CSRF is off by default in tests. Use the `submit()` helper for quizzes, since it fetches the ticket first.

## Deployment

`infra/deploy.sh` (systemd timer) pulls `main` and rebuilds the containers only. Nginx and systemd files in `infra/` are not applied by it; they must be copied on the server by hand (see README).

CI runs Ruff, pytest, Bandit, pip-audit, Gitleaks, Trivy and a ZAP baseline scan (rules in `.zap/rules.tsv`) on pull requests to `dev` and `main`.

## Status

After finishing any task (merge, delete, release, fix), update the Status section before ending.

### Open issues

- The site is offline because the hosting subscription ended.
- The README still describes the site as live.
- [CHECK] Whether a recent database backup exists outside the old server.
- Removed or renamed content stays in existing databases, because the loader never deletes.
- Three of the four CI workflows (tests, security, image scan) do not limit their token permissions.
- Most GitHub Actions are pinned by version tag, not by commit hash.
- There is no Dependabot and no monitoring.

### Next steps

1. Confirm a usable database backup before the old server or its disk is deleted.
2. Choose new hosting, or renew the old one.
3. Set up the server from the README, restore the database, and check the site over HTTPS.
4. Update the README if the site stays offline or moves.
5. Limit permissions in the three workflows and pin the Actions by hash.
6. Add Dependabot, then monitoring (on the README roadmap).
