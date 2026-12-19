# ClipperTV

Dashboard for Bay Area Clipper card riders. README.md is the user and self-hosting
guide; update it when setup or deployment changes. This file is for working on the
code.

## Commands

```bash
uv sync
uv run clippertv-migrate                 # apply pending migrations (--dry-run lists them)
uv run uvicorn clippertv.web.main:app --reload

uv run clippertv-ingest -v               # every user, back to their last fetch (>= 7 days)
uv run clippertv-ingest --only alice     # one user, by sign-in email prefix
uv run clippertv-ingest --file rides.csv # CSVs saved from clippercard.com
uv run clipper-download --email you@example.com --days 30   # CSVs to ./downloads, no DB
uv run clippertv-rebuild                 # rebuild the derived tables

uv run clippertv-stations refresh        # re-download GTFS/GBFS, rewrite stations/data/*.csv
uv run clippertv-stations check          # share of BART/Caltrain/ferry rides with a distance
uv run clippertv-stations fares          # per month, how many fares match the list fare

uv run pytest                            # tests (-k name for one)
uv run ruff check . && uv run ruff format . && uv run ty check
```

For local work, `TURSO_DATABASE_URL=file:clippertv.db` (any `TURSO_AUTH_TOKEN`) and
`DEV_AUTH_EMAIL` stand in for Turso and Cloudflare Access.

## How data flows

clippercard.com CSV → `raw_csv` → `rebuild()` → `boardings`, `purchases`,
`monthly_totals` → dashboard.

- **Raw tables** hold each source exactly as delivered; nothing derived goes there.
  `raw_csv` is the only one still written. `raw_statement` (Card Transaction History
  PDFs) and `raw_monthly` (older monthly statements) hold history from before the
  CSV. Every rebuild reads them, so never drop them.
- **Derived tables** are thrown away and rebuilt in one transaction after every
  ingest, never from a web request.
- **Counts** are boardings: every tap-on, $0 transfers included. Journeys (rides
  chained within 120 minutes, per card) are a separate count. Spend is fares +
  passes + adjustments; reloads fund fares and aren't spend.
- **Schema** changes only through migrations. The web app never creates or alters
  tables.

## Code map

### `ingest/`
- `clipper.py`: clippercard.com client. `login()` catches a wrong password (Clipper
  answers it with a 200 login page). `download_transactions()` returns one CSV text
  per ≤30-day chunk, in memory. `parse_csv()` → `CsvRide`. `ClipperSession` retries
  connection errors, timeouts, 429 and 5xx. `clipper-download` only writes files.
- `pipeline.py`: `store_rides()` upserts CSV rows into `raw_csv` on TRIP ID.

### `scheduler/`
- `service.py`: `run_ingestion()` and the `clippertv-ingest` CLI, reading Clipper
  credentials from the DB. Each user's window reaches back to `users.last_fetched_at`
  (capped at 65 days), so a missed run fills itself in. An account that fails on
  Clipper's side gets one more try 2 minutes later in the same run.
  `users.fetch_failures` counts failures; `needs_reauth` is set only after 3 refused
  logins in a row (Settings' card refresh follows the same rule). Only a refused
  login is the password's fault: a failed download (404, empty, 5xx) is
  `ClipperUnavailable`. Every run is logged in `ingest_runs`, without emails.
  `ingest_files()` backs `--file`.

### `data/`
- `db.py`: `Database`, used by web, ingest and rebuild. One connection per thread,
  stale-stream retry, rollback on failure, `transaction()`, `insert_rows()`.
- `turso_client.py`: opens the libSQL connection.
- `migrate.py` + `migrations/`: numbered `NNNN_name.sql` or `.py` (`up(conn)`),
  tracked in `schema_migrations`. The runner rejects gaps and duplicates. Never edit
  a migration that has shipped; add one. Parallel branches collide on numbers, so
  check main's highest right before merging.
- `queries.py`: charts and tables read `monthly_totals`; the rides feed (`rides()`,
  `RideFilter`) and month-to-date read `boardings` and `purchases`. `data_as_of()`
  is the last successful fetch.
- `domain.py`: frozen dataclasses (`Ride`, `Purchase`, `AggregateBucket`, ...).
- `models.py`, `user_store.py`: users and cards (Pydantic models, CRUD).

### `derive/`
- `modes.py`: operator names and Muni mode (bus, Metro, streetcar, cable car).
- `build.py`: pure functions from raw rows to boardings, purchases and monthly
  totals. Its docstring has the source precedence and dedup rules.
- `rebuild.py`: `rebuild(db)` replaces the derived tables.

### `stations/`
- `gtfs.py`: GTFS → stations and hop lengths along shapes; GBFS → Bay Wheels docks;
  all-pairs `straight_km` and `route_km`.
- `aliases.py`: `Resolver` maps a Clipper location to a station id by operator
  (hand `ALIASES`, then a unique normalized-name match).
- `fares.py`: dated fare snapshots, `FareTable.price(from, to, day)`,
  `charged_matches`.
- `refresh.py`: the `clippertv-stations` CLI.
- `data/*.csv`: checked in; review the diff after a refresh. The rebuild loads them
  and sets `station_id`, `end_station_id` and `list_fare` on boardings.

Fares are published adult fares, the cheapest that applies. A refresh adds a
snapshot only when prices change, dated by the feed's first service day; correct
`effective_from` in `fares.csv` to the agency's announced date. Golden Gate Ferry
fares aren't in its feed. Muni and buses get no station: Clipper records only the
tap-on stop, often just the line.

### `analytics/`
- `categories.py` (top N + "Other"), `comparison.py` (cross-rider months),
  `summary.py` (headline stats, `month_to_date()`), `transfers.py` (free and
  reduced transfers priced against the rider's own full fare, pass months excluded).

### `auth/`
- `crypto.py`: Fernet encryption for Clipper credentials.

### `web/`
- `main.py`: FastAPI app, CSRF middleware, static files, routers.
- `auth.py`, `cf_access.py`: verify the Cloudflare Access JWT (signature, audience,
  issuer) and create the user on first sign-in. Routes are sync `def`s, so blocking
  DB calls run in the thread pool.
- `same_origin.py`: refuses cross-site POST/DELETE via `Sec-Fetch-Site` / `Origin`.
- `deps.py`: shared dependencies; tests swap them with `app.dependency_overrides`.
- `routes.py`: dashboard and JSON endpoints. The headline compares month to date
  while the last fetch falls in the latest month, whole months otherwise.
- `rides.py`: the rides feed (`/api/rides`, `/partials/rides`), filtered by period,
  category, stop and card, 25 a page by cursor. Unfiltered, it shows the last 2 days
  with rides (at most 8). A filter form (mode, year, month, card, stop) sits on top;
  chart bars and table cells open it via `data-rides`.
- `settings_routes.py`: connect Clipper, rename or hide cards, categories, sharing.
- `templating.py`: `static()` adds a content hash to static URLs to bust caches.
  Files referenced from CSS `url()` aren't hashed: rename them when they change.
- `templates/`, `static/`: Jinja, HTMX, Chart.js, `style.css`, `dashboard.js`.

`config.py` holds `AppConfig` (category colors) and `EnvConfig` (environment).

## Identity

Cloudflare Access handles sign-in; the app has no passwords. Each request carries
an Access JWT (`Cf-Access-Jwt-Assertion` header or `CF_Authorization` cookie). The
app maps its email to a user, creating one on first visit. If only one of
`CF_ACCESS_TEAM_DOMAIN` / `CF_ACCESS_AUD` is set, everyone is refused. Users connect
Clipper in Settings; the credentials are checked against Clipper, stored encrypted
and used by the daily ingest.

- **account_number** (e.g. `100000000002`): the Clipper account id and the join key
  between cards and rides.
- **card_serial** (e.g. `1200000001`): the physical card. Only statement rows have it.
- **card_name**: a card's label. It names a card, never a person; whose rides they
  are comes from `clipper_cards.user_id`.
- **hidden**: a hidden card keeps its rides but is left off the dashboard, and the
  import won't re-add it.

User-facing copy says "rides", not trips or taps; "journeys" are chained rides.

## Deployment

`modal_app.py` runs on Modal, in the `kavwad` workspace (`.envrc` and
`.claude/settings.json` set `MODAL_PROFILE=kavwad`):

- `web`: the dashboard, one container warm from 6am to midnight Pacific.
- `keep_warm`: cron at midnight and 6am that sets `web`'s warm pool to 0 or 1. A
  deploy resets it to 1.
- `ingest`: daily at 5am Pacific, 7 days back, logins about 20 s apart. Mondays (or
  `--weekly`) read 65 days and retry users flagged `needs_reauth`, who are skipped
  on other days. A first Clipper failure pings the health check as a success; a
  repeat, or any other error, pings `/fail`. Pinned to US regions because Clipper
  turns away some others.
- `rebuild`: rebuilds the derived tables by hand.

`modal_migrate.py` applies migrations. A Modal secret named `clippertv` holds
`TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `ENCRYPTION_KEY`, `CF_ACCESS_TEAM_DOMAIN`,
`CF_ACCESS_AUD`, `APP_URL` and `HEALTHCHECK_URL`.

```bash
uv run modal run modal_migrate.py
uv run modal deploy modal_app.py
uv run modal run modal_app.py::ingest --only alice
```

The image installs dependencies with `uv_sync()` and mounts `src/` on
`PYTHONPATH`, since `uv_sync` doesn't install the package itself.

`transit.kavehwaddell.com` reaches Modal through a Cloudflare Worker (Modal custom
domains need a paid plan) that fetches the `*.modal.run` origin, forwards Access's
header and rewrites redirects. Cloudflare's edge caches static files for hours,
which is why static URLs carry a hash.

**CI** (`ci.yml`, every PR and push to main): ruff, ruff format, `ty check`, pytest,
and `uv audit`, which fails only on advisories a change adds. `audit.yml` runs daily
and keeps one `security-audit` issue open while main has known advisories.
Dependabot opens weekly uv and Actions bumps; minor and patch auto-merge when green,
majors wait for review.

**CD** (`deploy.yml`): after CI passes on a push to main, migrates and then deploys.
Needs the `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` secrets. Dependabot merges don't
deploy; they ship with the next push.

## Conventions

- Imports: stdlib, third-party, local. Type hints everywhere. 88-character lines.
- Tests mirror `src/` under `tests/`. Use in-memory libSQL with `migrate(conn)` for
  database tests; see `tests/web/test_rides.py` for a full app fixture.
