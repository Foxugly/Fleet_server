# Fleet_server

Django/DRF backend that monitors the Foxugly fleet. Celery beat collects, on fixed
intervals, GitHub (CI, Dependabot, PRs), Sentry (unresolved issues), per-vhost health
and TLS expiry, the box itself (disk, apt, services) and dependency locks. A read API
serves the result to a future SPA, behind password + mandatory TOTP.

## Layout

- `config/`: settings, urls, `/health/`, Sentry init, Celery app.
- `apps/api_auth`: JWT login, TOTP enrolment/verify, refresh cookie, throttles;
  commands `create_operator`, `reset_mfa`.
- `apps/inventory`: the apps of the fleet (`App` model, loader, validation, audit model).
- `apps/collect`: `sources/` (pure collectors: github, sentry, health, box, deps, fabric_agent),
  `store.py` (snapshots, 30-day purge), `tasks.py` (Celery tasks), `intervals.py`.
- `apps/reminders`: `Deadline` rows (« Échéances »: token/secret expiries, renewals).
- `apps/api`: read endpoints under `/api/v1/` (`overview/`, `sites/<slug>/`, `box/`,
  `fabric-agent/`, `deadlines/`, `refresh/<source>/`, `schema/`) and the colour rules in `status.py`.

Auth endpoints live under `/api/v1/auth/` (login, mfa/setup, mfa/verify, refresh, logout, me).

The OpenAPI schema is committed as `openapi-schema.yaml` (the SPA generates its client from it).
Changing an endpoint = regenerate it: `python manage.py spectacular --file openapi-schema.yaml --validate`
(CI fails when it is stale).

## Local setup (Windows)

    py -3.14 -m venv .venv
    .venv/Scripts/python.exe -m pip install --require-hashes --no-deps -r requirements.txt
    .venv/Scripts/python.exe -m pip install -r requirements-dev.txt
    copy .env.example .env
    .venv/Scripts/python.exe manage.py migrate
    .venv/Scripts/python.exe manage.py create_operator <username>
    .venv/Scripts/python.exe manage.py runserver

CI and production run Python 3.14 (the lock is universal).

Nothing loads `.env` automatically: settings read only the process environment, so
without this step `manage.py` refuses to start (`STATE` is required). Load the file into the
current shell before `migrate`, `runserver`, `makemigrations` or `celery`.

PowerShell:

    Get-Content .env | Where-Object { $_ -match '^\s*[^#].*=' } | ForEach-Object { $k, $v = $_ -split '=', 2; Set-Item "env:$($k.Trim())" $v.Trim() }

Git Bash:

    set -a; . ./.env; set +a

SQLite is used when `DB_ENGINE` is empty.

The operator enrols TOTP through the API at first sign-in (`POST /api/v1/auth/login/`,
then `mfa/setup/` and `mfa/verify/`). `manage.py reset_mfa <username>` lifts a lockout
and forces re-enrolment.

Collectors and beat locally (needs Redis; Windows requires the solo pool):

    .venv/Scripts/python.exe -m celery -A config worker -B --pool=solo -l info

## Tests

    .venv/Scripts/python.exe -m pytest -q --basetemp=.pytest_tmp
    .venv/Scripts/python.exe -m ruff check .
    .venv/Scripts/python.exe manage.py makemigrations --check --dry-run

pytest sets `STATE=DEV` itself (`config.settings_test`); `manage.py` needs `.env` loaded
(or `STATE=DEV` in the shell).

## Environment variables

Defaults in parentheses; all are listed in `.env.example`.

General
- `STATE` (required, no default): `DEV` or `PROD`; missing or anything else refuses to start
  (`.env.example` sets DEV; pytest uses `config.settings_test`, which sets DEV). `PROD` enables
  Sentry reporting (with `SENTRY_DSN` set) and requires `SECRET_KEY`, `ALLOWED_HOSTS`, `REDIS_URL`.
- `DEBUG` (true in DEV): Django debug, only possible in DEV (ignored in PROD); when off,
  HTTPS/HSTS/secure cookies apply.
- `SECRET_KEY`: required in PROD; in DEV, unset means a random key per process (set it in a
  dev `.env` to keep tokens and enrolled TOTP across restarts).
- `ALLOWED_HOSTS` (DEV only: 127.0.0.1,localhost,testserver), `CSRF_TRUSTED_ORIGINS`: comma lists.
- `LOG_LEVEL` (INFO).

Database
- `DB_ENGINE`: `postgresql` selects PostgreSQL, empty means SQLite.
- `DB_NAME` (fleet), `DB_USER` (fleet), `DB_PASSWORD`, `DB_HOST` (127.0.0.1),
  `DB_PORT` (5432), `DB_CONN_MAX_AGE` (60).

Auth
- `FLEET_MFA_ENCRYPTION_KEY`: derives the key encrypting TOTP secrets (else `SECRET_KEY`);
  changing it requires `reset_mfa` for every user.
- `FLEET_MFA_LOCKOUT_SECONDS` (86400): lockout after too many wrong codes.
- `JWT_ACCESS_MINUTES` (15), `JWT_REFRESH_DAYS` (7).
- `CORS_ALLOWED_ORIGINS` (localhost:4200): explicit origins, `*` is refused; credentials and
  the `X-Auth-Mode` header are allowed (cookie-mode SPA).
- `AUTH_REFRESH_COOKIE_NAME` (fleet_refresh), `AUTH_REFRESH_COOKIE_SECURE` (true).
- Throttles: `THROTTLE_ANON` (60/min), `THROTTLE_USER` (300/min), `THROTTLE_LOGIN` (10/hour),
  `THROTTLE_LOGIN_USERNAME` (20/hour), `THROTTLE_MFA` (5/min), `THROTTLE_MFA_USER` (5/min),
  `THROTTLE_REFRESH` (6/min, manual refresh), `THROTTLE_AGENT` (6/min per read token, Claude's snapshot).

Redis / Celery
- `REDIS_URL` (redis://127.0.0.1:6379/12): broker and results; Redis db 12 is Fleet's. When set
  explicitly it also backs the cache (throttle counters, prefix `fleet-cache`); required in
  PROD, unset in DEV = per-process LocMem.

Collectors
- `FLEET_GITHUB_READ_TOKEN`: read-only token; must cover every repo in the inventory.
- `FLEET_SENTRY_TOKEN`: read-only Sentry token.
- `FLEET_SENTRY_ORG` (foxugly-srl), `FLEET_SENTRY_API` (https://de.sentry.io/api/0/).
- `FLEET_FABRIC_TOKEN`: bearer token for Fabric's read-only `GET /api/v1/fleet/agents/`; same
  value as Fabric's `FABRIC_FLEET_READ_TOKEN`. Unset = the agent card shows an error.
- `FLEET_FABRIC_URL` (https://fabric.foxugly.com, https only), `FLEET_FABRIC_REPO` (Foxugly/Fabric).

Sentry (self-reporting)
- `SENTRY_DSN`: reporting needs it AND (`STATE=PROD` or `SENTRY_ENABLE`). `SENTRY_ENABLE` (report outside PROD), `SENTRY_ENVIRONMENT` (STATE),
  `SENTRY_RELEASE`, `SENTRY_TRACES_SAMPLE_RATE` (0).

## Inventory

The apps live in the database (`App` model), not in a file. The 17 original apps were
imported by migration `0002_import_fleet_yaml`. Each app has `slug`, `repos`, `vhosts`,
`health_path`, `sentry_projects`, `python_locks` / `npm_locks` (`Owner/Repo:path`),
`deployed`, `actions_allowed`, and `archived_at` (an archived app is left out of the
overview, collection and `/updates/`, but its detail page still answers). Adding or
editing an app goes through the API / Fleet's "Apps" page (coming). A new repo must also be covered by the GitHub read token
(add it to the token's repository selection), otherwise its collection errors.

`GET /api/v1/app-choices/?repos=Owner/Repo` feeds the form's closed lists: the `Foxugly/*`
repos the read token lists (plus Foxugly's public ones), the Sentry organisation's project
slugs, and the `requirements.txt` / `package-lock.json` files of the given repos' default
branch. Cached 10 minutes (trees per repo); a failing or unconfigured source empties its
lists and is named in `unavailable` (the form then falls back to free entry). Writes are
still validated by `clean_app` alone, so a stored value missing from these lists stays valid.

## Deadlines

`Deadline` rows (`label`, `due_on`, `note`): token and secret expiries, plan renewals. Seeded by
migration `reminders.0002` (Dependabot auto-merge PAT 2027-10-16, EC2 Savings Plan 2027-10-15,
Entra secrets Flashcards ≈ 2028-12-06 and WPIA ≈ 2028-12-09; `LOCK_REFRESH_TOKEN` is not seeded:
its expiry is recorded nowhere and GitHub cannot read it for a personal account's PAT). Edited
from the SPA's « Échéances » page; like the inventory, every write needs a fresh `totp_code`
(`POST /deadlines/`, `PUT /deadlines/<id>/`, `POST /deadlines/<id>/delete/`), checked after
validation. `GET /deadlines/` adds `days_left` and `state`: `past` (passed), `soon` (under 60
days, `SOON_DAYS`), `ok`. `/overview/` carries `deadlines: {soon, past}` for its banner. No
audit trail (unlike the inventory).

## Fabric agent

`GET /api/v1/fabric-agent/` (source `agent`, subject `fabric`, every 15 min): is the Fabric
agent on the owner's PC online and running `main`? Presence and version come from Fabric's
`GET /api/v1/fleet/agents/` (bearer `FLEET_FABRIC_TOKEN`; name, status, online, version, last
connected/activity, nothing else). The agent reports `<version>+g<commit>` (its checkout's
HEAD). The expected code is read on GitHub `main` with the read token: `agent/pyproject.toml`'s
version and the last commit touching `agent/` and `shared/`. Per agent, `up_to_date` is true when
the version matches and `compare/<that commit>...<agent commit>` is `ahead` or `identical` for
both; false with `reason` `version` or `behind`; null (cannot tell) with `unparsable`,
`no_commit` (old agent without the suffix) or `unknown_commit` (commit not on GitHub). Colour:
orange `agent_outdated` per outdated agent; notes `agent_unverified`, `agent_none`; offline is
shown but never coloured (the PC sleeps).

## Collection intervals

`apps/collect/intervals.py`: health 5 min, github 15 min, sentry 15 min, box 1 h,
deps 6 h, agent 15 min; snapshots older than 30 days are purged daily. A snapshot older than 3x its
interval is shown as stale.

## Colour rules

Pure logic in `apps/api/status.py`: red for a failing health check, TLS verification
failure or under 14 days left, disk at 90% or more, critical/high findings; orange for
other findings; green when clean; `stale` and `error` when data is old or collection failed.

Box: red for a failed unit, a security update or a full disk; orange for other apt
updates, a pending reboot (`/var/run/reboot-required`, or a newer kernel per needrestart) and
services still running replaced libraries (`restart_pending`). That last list needs root: the
collector only reads `/var/lib/fleet-box/needrestart`, written by root's `fleet-needrestart`
timer (every 15 min and after each dpkg run; sources in foxugly-ops `tools/needrestart/`).
No file (timer not installed) = `needrestart: null`, nothing counted.

Backups (« Sauvegardes », `apps/api/backups.py`, computed at read time in `/box/` `backups`
and `/overview/` `backups.state`; not part of the box cell). The box collector reads two files
root writes: `/var/lib/fleet-box/db-backup` (key=value `result`, `exit`, `finished`, after each
weekly pg_dump -> S3 run) and `/var/lib/fleet-box/snapshots` (JSON from the daily DLM check:
`checked_at`, `policy_state`, `latest`, `count`, or `error`). A missing file is `warn`
(unknown); an unreadable or garbled one fails the box collection, like needrestart.
DB dumps: `bad` when `result` is not `success` or the run is older than 8 days. Snapshots:
`bad` on a checker error, a policy not `ENABLED`, no snapshot, a snapshot in `error` or one
older than 8 days; `warn` when the checker is silent for more than 2 days. Overall = worst.

Blocked updates: the deps collector marks an outdated item `blocked_by` when an installed
package holds it back, i.e. its constraint on the item accepts the current version but not
the latest (e.g. `typescript` 7 while `@angular/compiler-cli` 22 declares `>=6.0 <6.1`).
npm reads the lock's `peerDependencies` (optional peers only when installed) with the
in-house matcher `apps/collect/sources/npm_semver.py`; Python reads `requires_dist` of each
installed release (`/pypi/<pkg>/<ver>/json`, markers evaluated for CPython 3.14 / Linux,
extras-only requirements skipped), cached forever in the Django cache (Redis) because a
release never changes: one PyPI call per new (package, version), only for locks with at
least one outdated item. A range the matcher does not understand is never blocking. Each
blocker carries `newer` when its latest release (known for checked packages) lifts the
block. Blocked items do not count: a deps cell with only blocked items is green, with
`reason` and `notes` = `blocked_updates`; with others it stays orange (count = unblocked)
and still carries the note. In `/updates/`, a group without a `[fleet]` issue but with
blocked members gets `blocked = {issues: [], by: [...]}` and progress `waiting` (`retry`
when a blocker's newer release lifts it).

Every blocker carries `kind`: `package` (above) or `hold`. Held updates: for a Python lock
`<dir>/requirements.txt` the collector also reads `<dir>/requirements.in` from main (one more
GitHub call; `requirements/base.in` too for a `requirements/` layout; without any `.in`, the
sibling `pyproject.toml` and its `[project]` `dependencies` + `optional-dependencies`, for
projects locked with `uv pip compile pyproject.toml` like Fabric; its note is the item's
same-line comment or the comment block right above, from its first `hold` line if any;
missing = no holds, a failed read fails the lock, unparsable TOML = no holds). An outdated item whose latest release an upper bound on that
package excludes is held: `<`, `<=`, `~=`, `==X.*`, or `!=` naming the latest. `>`, `>=` and a
plain `==X.Y.Z` pin (Dependabot bumps those) never hold. The hold is the item's first
blocker: `{"kind": "hold", "package": "requirements.in", "version": "", "range": "<3",
"note": "...", "newer": null}`, `note` being the requirement's comment (same line or the
comment-only line right above, one starting with `hold` first, else the same-line one), untrusted: control and bidi characters dropped, one
line, 160 characters max, rendered as plain text. Only a commented bound is a hold: the
same bound without any comment (same line or right above) is a routine cap, the blocker
`{"kind": "cap", ..., "note": ""}`. A cap blocks nothing: the item counts as outdated (the
cell stays orange, no note), and in `/updates/` a group whose only blockers are caps keeps
progress `none` (in the « all updates » prompt) with the caps listed last in
`blocked.by`, for the UI to show it as « à décider ». Held items do not count either: the cell
gets a separate `held_updates` note (`n`, `package`, `latest`, `file`, `range`, `note`),
next to `blocked_updates` (which then counts only the non-held items). In `/updates/` a hold
counts only when every member of the group holds the update; such a group is `waiting`
on `by = [{kind: hold, ...}]`. npm holds come from the repo's `.github/dependabot.yml`
(one more GitHub call per npm lock; missing = no holds, a failed read fails the lock,
unparsable YAML = no holds): an `ignore` rule of an `npm` block whose `directory` (or a
`directories` glob) is the lock's folder holds an item when its `dependency-name` (`*`
wildcards) matches and the latest release is a bump of an ignored `update-types`
(`range: "semver-major"`...), satisfies one of its `versions` (npm range, `range` = that
range), or the rule has neither (`range: "*"`); `package` is `dependabot.yml`, `note` the
entry's same-line comment or the comment block heading its group. How to declare a hold:
`OPERATIONS.md` §3.28.

## Dependencies

Edit `requirements.in`, then regenerate the lock:

    uv pip compile requirements.in --generate-hashes --universal --python-version 3.14 -o requirements.txt

## Security notes

- Tokens are read-only. Fleet never reads other sites' virtualenvs nor `/etc/letsencrypt`
  (TLS expiry is probed over the network, locks are fetched from GitHub).
- In prod it runs as the unprivileged user `fleet` (plan 3); secrets come from SSM
  `/fleet/prod` into `/run/fleet/.env`.
- Every API route except login/MFA/refresh and `agent/` requires a JWT; TOTP is mandatory.

## Claude read access

Claude reads the fleet in one call, without the dashboard's password + TOTP:

- `GET /api/v1/agent/snapshot/`: `overview`, `updates` (scope `all`: locked → latest
  versions, Dependabot alerts, linked PRs and `[fleet]` issues, `blocked_by`, `held`),
  `box`, `fabric_agent`; `GET /api/v1/agent/sites/<slug>/`: one site's detail. Same bodies
  as the SPA (`apps/api/builders.py`); nothing is collected or written.
- Auth (`apps/api_auth/read_token.py`): a `fleetro_…` bearer token (`ReadToken`, only its
  SHA-256 stored), accepted **only** from `127.0.0.1`/`::1` without `X-Forwarded-For` /
  `X-Real-IP`; nginx returns 404 on `/api/v1/agent/`. Every refusal is a 404; the JWT is not
  accepted there and the token is accepted nowhere else. Each call is logged
  (`agent read: token=<name> path=<path>`) and sets `last_used_at`.
- Two factors: the box's SSH key and the token file `/home/ubuntu/.fleet-agent-hdr`
  (`600 ubuntu`), which no app user can read. It holds the `Authorization`, `Host: fleet-api.foxugly.com`
  and `X-Forwarded-Proto: https` lines: in PROD Django refuses `Host: 127.0.0.1` (400) and
  redirects non-https calls (301), as the deploy's health check knows. Claude calls
  `ssh … "curl -sf -H @/home/ubuntu/.fleet-agent-hdr http://127.0.0.1:8014/api/v1/agent/snapshot/"`.
- Tokens: `manage.py read_token create <name> [--header]` (shown once), `list`, `revoke <name>`.
  Install / revoke on the box: `deploy/README.md` « Claude read token ».
