# ClipperTV Development Guide

@AGENTS.md

The rules are in AGENTS.md. This file is the reference: how each part works and why.

## Quick Commands
```bash
# Run FastAPI app
uv sync
uv run uvicorn clippertv.web.main:app --reload --host 0.0.0.0

# Ingestion (all accounts; Modal runs it daily, see Deployment)
uv run clippertv-ingest -v                  # each user back to their last fetch, >= 7 days
uv run clippertv-ingest --only kavwad       # one user (sign-in email prefix)
uv run clippertv-ingest --file rides.csv    # a CSV saved from clippercard.com
uv run clipper-download --email you@x.com --days 30   # CSVs to ./downloads, no DB

# Checks
uv run python scripts/check.py       # All of them: lint, format, types, comments, tests
uv run pytest -n auto                # All tests
uv run pytest -k test_name           # Specific test
uv run --with playwright python -m tests.scenarios   # pictures of ~30 made-up riders

# DB migrations
uv run clippertv-migrate             # apply pending migrations (--dry-run to list)

# Backups (nightly to R2; see Deployment > Backups)
uv run modal run modal_app.py::backup       # make one now
uv run modal run modal_restore.py --date 2026-12-19   # fetch one to ./backups
uv run clippertv-restore backups/<file> --into libsql://<new-db>

# Stations (reference data from public GTFS/GBFS feeds)
uv run clippertv-stations refresh    # re-download feeds, rewrite stations/data/*.csv
uv run clippertv-stations check      # share of BART/Caltrain/ferry boardings with a distance
uv run clippertv-stations fares      # per month, how many charged fares match the list fare
uv run clippertv-stations lines      # re-download bus feeds, rewrite stations/data/lines.csv
```

## Dependencies

All runtime deps live in `[project.dependencies]` and install with `uv sync`:
- Database: `libsql` (Turso client)
- Auth: `pyjwt` (Cloudflare Access tokens), `cryptography`, `pydantic[email]`
- HTTP: `requests`, `beautifulsoup4`
- Backups: `boto3` (R2's S3 API)
- Web: `fastapi`, `jinja2`, `uvicorn`, `python-multipart`
- Share images: `resvg-py` (SVG to PNG)

Dev/deploy tooling is in the `dev` dependency-group: `pytest`, `pytest-xdist`, `ruff`, `ty`, `modal`.

## Architecture

### Ingestion (`src/clippertv/ingest/`)
- `clipper.py` - clippercard.com client: `login()` (a wrong password comes back as a 200 login page and is caught there), `download_transactions()` (one CSV text per 30-day chunk, or `chunk_days`, in memory; Clipper cuts a download at its newest 100 rows without saying so (`ROW_CAP`), so a full one is asked for again in halves), `parse_csv()` → `CsvRide` rows (an unknown format is an error, never "no rides"). `login()` also reads the page it lands on: `session.cards`, the account's cards and their nicknames (None if the page can't be read, so "no card" is only said of a page that would list them; counted in `users.clipper_card_count`). `fetch_card_type()` reads a card's own page ("Adult", "Senior"). `iter_orders()` / `parse_orders()` get the order history CSV: passes, reloads and refunds, right only from `ORDERS_START` (Dec 2025) on. `ClipperSession` retries connection errors, 429 and 5xx itself. `clipper-download` only saves CSVs to files
- `pipeline.py` - `store_rides()`: upserts CSV rows into `raw_csv` on TRIP ID, exactly as delivered. `store_orders()` does the same for `raw_orders`, leaving out the two payment columns (they describe the rider's bank card)
- `card_checks.py` - Which days of each card's history Clipper has answered for (table
  `card_checks`: ranges per card). A blank download is no proof of no rides, so days with none are
  asked for again (the next day, then two and four weeks on) before they're believed, each card
  judged by its own rows. Days never asked for (a card added to an account later, an outage past
  `MAX_CATCHUP_DAYS`, a stretch Clipper failed during a first import, which skips up to
  `MAX_SKIPPED`) are gaps. After each regular fetch `service._fill_gaps()` asks for up to
  `GAP_WINDOWS` 92-day windows of either, newest first, at most `GAP_SECONDS` a run (`gaps` in the
  `ingest.user` event); one that still fails on the weekly run is an error.
  A card added in the last `NEW_CARD_DAYS` has its last three months asked for on every run until
  its first ride comes, since Clipper can take days to load it. First rides undo the card's
  earlier empty answers, and its whole history follows in the same run
- `bankcard.py` - Contactless bank-card trip history, which riders download themselves from
  clippercard.com/bankcardtriphistory (it needs the card's number, expiry and CVV, which we never
  ask for or keep) and upload in Settings. `parse_bankcard_csv()` (5 columns: no card, no places),
  `store_bank_rides()` upserts into `raw_bankcard` on (user, TRIP ID) for one bank card (rows are
  per uploader, so a made-up file can't touch another rider's; trips already on the rider's own
  Clipper card are left out; picking another of your bank cards moves them),
  `due_for_upload()` (no upload since last month ended in the Bay Area drives the dashboard nudge, which "I didn't ride transit in November", there or on the card in Settings, closes by counting the card as uploaded the moment this month began). A bank card is a
  `clipper_cards` row with `kind = 'bank'` and a made-up `bank-...` account_number
- `lyft_bike.py` - Lyft Bike (Bay Wheels) rides, which aren't on Clipper. A rider's Lyft data
  download (account.lyft.com/privacy/data: `lyft_bike_scooters.csv`, times and coordinates, no
  prices) goes into `raw_lyft_ride`; ride receipt emails (real price, stops, Receipt #) go into
  `raw_lyft_email` whole, and are parsed only in the rebuild, so a parser fix plus a rebuild
  re-reads every stored email. The ride history page (account.lyftbikes.com/ride-history, behind
  a texted code, so read by hand) has every ride's price, free ones included: its text goes into
  `raw_lyft_history` and prices rides with no receipt. `clippertv-lyft-import --email <user> <files>` loads any of the three. Only receipts are kept (Lyft's sign-in alerts and the like are dropped). A group ride sends the payer one receipt per rider: their own is a ride, a friend's fare and a cancelled reservation are Lyft Bike spend (`purchases` kind `adjustment`), and reservations stay out of the rides panel. The
  rebuild pairs receipts to rides; a ride with no receipt gets an estimated fare
  (`derive/bike_prices.py`, `boardings.fare_estimated`): minutes ridden and
  reserved at the rate on the rider's nearest receipt, else the published member or non-member one
  (`users.bike_member_since`, asked in Settings; unset means a member). Add each price change to
  its tables, dated by Lyft's email. Rides in other cities (New York's Citi Bike, say) stay in the
  raw tables only, and a friend's group ride, which the download lists too, isn't a ride. Rides land on a `clipper_cards` row with
  `kind = 'lyft'` (account `lyftbike:<user_id>`). Riders upload only `lyft_bike_scooters.csv` from
  their download in Settings (a whole zip is refused unopened). A stored Lyft email no parser recognizes
  (`unreadable_emails()`) makes the daily ingest ping `/fail` until the parser learns it
- `tap.py` - Forwarded receipts. Each rider gets `<token>@clippertv.app` (table
  `tap_addresses`, shown in Settings, renewable). Cloudflare Email Routing handles all of
  clippertv.app's mail: its catch-all goes to the Email Worker in `workers/tap-email`, which
  forwards personal names (`FORWARDS`) and posts anything shaped like a token to `/inbound/email`
  (`web/inbound.py`, not behind Access; the token is the credential, plus bearer `INBOUND_SECRET`
  when set; 404 bounces an unknown address). Lyft receipts (auto-forwarded or forwarded by hand) are stored and start a
  rebuild; Gmail's forwarding confirmation (a code in the subject, or now a link to mail-settings.google.com, migration 0015) is kept for Settings to show
Raw tables hold each source exactly as Clipper delivered it; nothing derived is stored there.
`raw_statement` (Card Transaction History PDFs) and `raw_monthly` (the old app's parsed
monthly statements) hold history older than the CSV. They were loaded once in Dec 2026 and
nothing writes to them now, but every rebuild reads them, so never drop them. The loader
that filled them is in git history (`src/clippertv/ingest/backfill.py`, removed after use).

### Scheduler (`src/clippertv/scheduler/`)
- `service.py` - Platform-agnostic ingestion runner (`run_ingestion()`, `clippertv-ingest` CLI); reads Clipper credentials from DB. In production it runs as a daily Modal cron in `modal_app.py` (see Deployment). Each user's window reaches back to their last successful fetch (`users.last_fetched_at`, capped at 65 days), so a missed run backfills itself. A user never fetched gets all of Clipper's CSV history, from `HISTORY_START` (2023-01-01, a fixed start), in ~17 three-month chunks spaced ~2 s apart (more for a rider whose chunks come back full), newest month first, each stored as it arrives with rebuilds along the way so the dashboard fills in (it polls `/api/freshness` and shows the import's progress); a first import that found no rides at all is asked for in full again, since Clipper can send an empty history and have it all hours later: 15 minutes later, then at doubling gaps for a day (`first_import.py`'s `retry_empty_histories()`, from Modal's `retry_empty_imports`), then on every run for `EMPTY_HISTORY_DAYS`, then weekly; connecting Clipper in Settings starts that first import at once (`scheduler/first_import.py` spawns Modal's `first_import`; off Modal the next scheduled run does it). Entering a working password again starts the same function to catch up from the last fetch, however long ago (`users.catch_up_at`, `catch_up_state()`); a different Clipper login gets its whole history. If Clipper fails it, the dashboard offers "Try again" (`/settings/clipper/retry`). `--only`/`user_id` run one user. Clipper failures count in `users.fetch_failures`; `needs_reauth` is set only after 3 turned-away logins in a row (Settings' card refresh follows the same rule). Only a refused login is the password's fault: a failed CSV download (404, empty, 5xx) is `ClipperUnavailable`. Each run is logged in `ingest_runs` (trigger, status, per-user rows seen/new and newest ride per card; no emails). `--only <email prefix>` runs one user. After the rides, each run reads the type of cards that have none yet (all of them on the weekly run) and the orders since `users.orders_fetched_at`; neither failing fails the import, but orders unread for a week is an error. An operator, PASS name, ordered product or kind of refund never stored before is reported as a first sighting (in `ingest_runs`, the log, and a one-time `/fail` health ping) so a new agency or fare product gets checked (an order for a new card lists the card's nickname, which is never reported: `passes.unfamiliar()`). Accounts that fail on Clipper's side get one more try 2 minutes later in the same run (counted once). `ingest_files()` / `--file` stores saved CSVs.
- `growth.py` - `check_growth()`: after the daily ingest, pages once per limit we're close to outgrowing (25 friends, 40 riders on Cloudflare's free 50, import times near Modal's cut-offs). Numbers and reasons are in `LIMITS`; `growth_pages` remembers what has paged
- `__main__.py` - `python -m clippertv.scheduler` support

### Emails (`src/clippertv/mail/`)
Emails to riders, through Resend (`RESEND_API_KEY`). The `emails` cron runs at 8 AM Pacific, and at 9 for whatever didn't go; `import_email` tells a new rider their first import is done, 2 minutes after it is. **`RIDERS_GET_EMAIL` in `run.py` is the master switch** (on since December 31, 2026): turned off, the cron only logs who would get what. `modal run modal_app.py::emails --only kavwad` really sends one user what they're due, `--samples` one of each kind.
- `rules.py` - Pure functions: what a rider is due and why nobody gets too many (its docstring lists the rules: one email a day, one per wrong password, a first import that found nothing only after a day, one ever per person asking to race and per person joining by race link, the month from the 3rd to the 7th once the data is in). Someone whose only rides are on a bank card that's behind is asked to upload, once per lapse, instead of being sent a low number
- `month.py` - The month's numbers (`build_month()`), December's with the year's recap on top, and what a first import found (`build_first_import()`). `race.py` - `race_now()`: the standings and the rider's own count for the race emails, only from up-to-date rides. No station names or ride times in any email
- `write.py` - The words. `render.py` - An email is a list of parts, rendered as HTML (tables, inline styles) and plain text. Its two pictures (the logo, the skyline) come from `scripts/build_email_art.py`. `plain()` makes other people's names safe: they can't carry a link
- `send.py` - `Resend` (same idempotency key for every try) in production, `Folder` (`tmp/emails/`) anywhere else
- `store.py` - `email_settings` (three switches, on by default, and the secret in unsubscribe links) and `email_log` (every email, by a key that says what it was about). A key is claimed before sending, so a crash can lose an email but never doubles it
`web/email_routes.py` is `/email/<token>`, a public path in Access: opening it changes nothing (mail scanners open links), the button or Gmail's own unsubscribe does. `users.import_seen_at` is set once, when a rider looks at the dashboard after their first import (`/api/freshness`, not with `away=1`: nobody has touched the page for 2 minutes).

### Data Layer (`src/clippertv/data/`)
- `domain.py` - Typed dataclasses (Trip, AggregateBucket, RiderSummary)
- `migrate.py` - Migration runner (`clippertv-migrate`); applied versions live in `schema_migrations`
- `migrations/` - Numbered `NNNN_name.sql` / `.py` (`up(conn)`) files; never edit one that has shipped, add a new one
- `queries.py` - Dashboard queries: charts and tables read `monthly_totals`; the rides feed (`rides()`, `RideFilter`) and month-to-date totals read `boardings` and `purchases`; `data_as_of()` is the last successful fetch (`users.last_fetched_at`, falling back to `raw_csv.last_seen`), or the last upload for a rider with only bank cards
- `db.py` - `Database` (web, ingest, rebuild): a pool of open connections shared by all threads (a new one costs a second round trip, and Turso drops idle ones), retry when one was dropped, rollback on failure, `transaction()`; `read_all()` runs several SELECTs (`Read`) in one round trip; `get_database()`; `insert_rows()` for multi-row inserts, `sync_rows()` to make a table match a list writing only the differences (Turso limits rows written per month)
- `http_reader.py` - The web app's reads, over Turso's HTTP API: libsql holds Python's global lock for a whole round trip, freezing every other request, and takes two trips per statement. Writes, the ingest and the rebuild stay on libsql
- `backup.py` - The nightly backup (`run_backup()`: one read transaction → SQLite file, gzip, encrypt, upload, read back and compare) and `clippertv-restore`, which loads one into an empty database only
- `turso_client.py` - `connect()`: opens a Turso connection
- `models.py` - Pydantic models (User, ClipperCard)
- `user_store.py` - User/ClipperCard CRUD operations

### Derived layer (`src/clippertv/derive/`)
- `modes.py` - Operator names, Muni mode (bus / Metro / streetcar / cable car), `line_name(op, code)` and matching the CSV's Muni line names to codes (names come from `stations/data/lines.csv`). `line_code()` renames the codes Clipper files a line under (Muni `CC60` is the Powell/Hyde cable car, AC Transit `301` the 1T, `137` Dumbarton Express); add one only when the rides show which line it is
- `build.py` - Pure functions: raw rows → `boardings` (one per tap-on, exits folded in, journeys within 120 min, transfers marked; a journey's number comes from its first ride, so it stays put when rides are added), `purchases` (passes, reloads, adjustments) and `monthly_totals` per card, month and category. Source precedence and dedup rules are in its docstring. `passes.py` prices passes the CSV shows being ridden but never bought (published adult prices by date; AC Transit's runs 31 days from its first ride). Purchases since Dec 2025 come from `raw_orders` (`from_orders()`). A refund there is a `purchases` row of kind `refund` that no total counts, until we've seen whether Clipper also corrects the ride's fare
- `rebuild.py` - `rebuild(db)`: recomputes the derived tables and writes only the rows that changed, in one transaction (`clippertv-rebuild`; `rows_written` in its event). Runs after every ingest, never from a web request
- `background.py` - `request_rebuild()`: a bank-card upload spawns Modal's `rebuild` function (one at a time); off Modal it does nothing and the next ingest rebuilds

### Stations (`src/clippertv/stations/`)
- `gtfs.py` - Pure functions: GTFS → stations (parent stations) and hop lengths along shapes; GBFS → Bay Wheels docks; all-pairs `straight_km` / `route_km` (Dijkstra, transfers free)
- `aliases.py` - `Resolver`: Clipper location string → station id, by operator (hand `ALIASES`, then a unique normalized-name match); Golden Gate ferries, tapped only once, get their other end from the route code (`L-SF`), from every route having San Francisco at one end, or from the fare (`_GG_FARES`: add the new ones each July 1)
- `lines.py` - Every agency's bus/Metro/streetcar lines (`data/lines.csv`: operator, code, cleaned GTFS name, active) for line names and "N of M" totals (`Line.counted` leaves out school trips, Muni's rail-replacement buses and lines gone from the feed; lines a feed drops stay, inactive). `NAME_FIXES` spells a few Muni names the way Clipper does. `data/station_lines.csv`: which BART lines stop at each station (shown as lettered badges); `lines_between(a, b)` gives the lines a station pair could have taken (Clipper doesn't record which). `refresh` writes both; `lines` refreshes only the bus list (set `MOB_REFRESH_TOKEN` to read AC Transit's and SamTrans's newest feeds from the Mobility Database API)
- `fares.py` - Dated fare snapshots (`add_snapshot`), `FareTable.price(from, to, day)`, and `charged_matches` (allows the BART HVD purse and the $2.85 transfer credit)
- `refresh.py` - `clippertv-stations refresh` (feeds → checked-in CSVs; falls back to the Mobility Database mirror), `check` and `fares`
- `data/stations.csv`, `data/distances.csv`, `data/fares.csv` - Checked in; review the diff after a refresh. Stations a feed drops stay in `stations.csv` with `active` 0 (with their distances), so older rides keep them; "N of M" totals count active ones plus any retired one the rider used. `.github/workflows/reference-data.yml` runs `refresh` and `lines` monthly and opens a PR from `data/refresh` when anything changed. The files are the only copy code reads (`reference.py`); the rebuild sets `boardings.station_id` / `end_station_id` / `list_fare` from them. The `stations`, `station_distances` and `fares` tables are leftovers nothing reads or writes
Fares are published adult fares (GTFS v1 rules; the cheapest that applies). A refresh adds a snapshot only when prices change, dated by the feed's first service day: correct `effective_from` in `fares.csv` to the agency's announced date. Golden Gate Ferry fares aren't in its feed. Rides before a system's first snapshot get no `list_fare`, nor do those on a card whose type isn't Adult. Pre-2026 snapshots came from archived feeds; see the `fares.py` docstring for their dates and the Caltrain Clipper discount.
Muni and buses get no station: Clipper records only the tap-on stop, often just the line.

Totals are transit: a plain "rides" or "spent" number (headline, year to date, share images, streaks) leaves out Lyft Bike, which appears only under its own name (its box at the top of the dashboard, per-mode tables, rides by system, its own race on Friends). A rider with no transit rides at all has their bike rides counted everywhere. The rides feed lists everything.

Counts are boardings (every tap-on, $0 transfers included); journeys are a separate count. Spend = fares + passes + adjustments; reloads fund fares and are not spend.

### Analytics (`src/clippertv/analytics/`)
- `categories.py` - Category collapsing: the 8 most-ridden systems keep their name, two or more left over become "Other" (`users.display_categories`, an old setting, is no longer read)
- `comparison.py` - Which months a chart covers. Charts show complete months only (`full_months()`): not the current one, nor the one a rider's last fetch cut short. Friends compares the months the viewer's own data covers (`viewer_window()`); each person's line is zero for a month without rides inside their data and null (no line) outside it. Monthly activity shows empty months too. With more than 6 people the Race chart (`raceChart()` in `dashboard.js`) keeps in color only the viewer, the top 3 of the standings shown above it, and names or lines tapped
- `standings.py` - `standing()`: who's ahead in a month or year, the viewer's place and the gap to the next person. A finished month ranks everyone whose data covers it; what's under way ranks those fetched in the last `CURRENT_DAYS`, and the rest sit out. In a month's first days (`SETTLING_DAYS`) the headline keeps last month's result. `routes._standings()` feeds every spot that shows a place (the lines under the month's and year's rides, the Race tab's boards (the dashboard's first tab), the "1st" flags on Monthly activity, the Race columns), so they agree. `all_time()` counts the finished months each person won, ties included: "17 months won" under the all-time rides (or "Best: 2nd in Nov" for someone who never has) and one line under the Race tab's boards, which rank by rides only. `passes()` replays the month under way day by day for the news strip ("You passed Maya"): quiet for its first `QUIET_DAYS`, then only a lead of `CLEAR_LEAD` rides counts, and only since the two linked. Only ride counts are shared with friends: ranking anything else (streaks, systems) needs an opt-in
- `summary.py` - Dashboard summary stats, `month_to_date()` spans
- `routes.py` - `summarize()`: a rider's routes on every system (bus lines by code, train/ferry station pairs and Lyft Bike dock pairs either direction), by year, first taken, and how many of each system's lines/stations/docks they've seen, systems ridden of all Clipper systems, top station, BART line badges for station pairs; `top_route()` for a month, a year or ever; feeds the Routes tab and the summary. Tapping a system in "Your reach" (or "3 of 23 systems", for all of them) opens "2 down, 48 to go" in the share card's style, a tile for each, the ridden ones filled in (`/partials/reach`, `places()`)
- `news.py` - `latest_news()`: what's new for a rider, for the dashboard's strip (`partials/news.html`): firsts (system, line, station) and records (busiest month/week/day, longest streak, round numbers), and passing a friend or being passed in this month's race (`standings.passes()`), biggest first, at most 30 days old, until dismissed (`users.news_seen`, `POST /news/seen`). New riders aren't flooded: nothing up to the day their first import finished (`users.news_from`) is news, and firsts need 60 days of rides to compare with. `News.rides` is the rides filter the strip's title opens. `ride_tags()` marks the rides that were firsts in the feed. Riders with only bank cards or Lyft Bike get the tags but no strip
- `streaks.py` - `current_streak()`: the days or weeks in a row a rider is on now (at least 3). A day only breaks one once it's `LATE_DAYS` behind the data, since Clipper posts some rides late; `headline_streaks()` picks the one the dashboard's summary shows (days, or weeks when no day streak is going) and the best of its kind
- `recap.py` - `build_recap()`: a rider's year for the season recap ("Previously on ClipperTV", #41): rides by system, days, months, most-ridden line (a whole system where you tap on and off), systems and firsts, train and ferry miles, rider sign (`transit_type()`: OWL, COMMUTER, ...: the trait furthest past its own threshold), bill, race. `Recap.cards()` leaves out cards without enough to say; `SHAREABLE` leaves out those with money, times or friends. A year's recap opens on December 1 (`open_years()`)
- `transfers.py` - `transfer_savings()`: free and reduced-fare transfers priced against the rider's own nearest full fare for the same ride (pass months excluded)

### Share images (`src/clippertv/share/`)
Posters of a rider's own numbers (1080x1350 PNG), first phase of Wrapped (#41, #45).
- `build.py` - `ShareData`: what a rider can share (`groups()`) and each image by key (`rides:2026`, `rides:2026-12`, `rides:all`, `months` (the last 12 as a skyline), `systems`, `line:2026:AC Transit:51B`, `line:2026:BART`, `race:2026-11` (a month they came 1st in alone: "1st of 4", with friends' lanes to scale but never their names or numbers), `streak:days`, `streak:weeks`). Says "N more than" only when it's more; only a streak still going is offered, and streaks skip hand-entered rides (placeholder dates)
- `cards.py` - Pure functions, numbers → SVG. No spending, ride times or station names on any image: a train's usual pair can give away home and work, so trains, ferries and bikes are shared by system
- `draw.py` - Text fitting, readable colors, SVG → PNG with `resvg-py` and the fonts in `fonts/` only (built by `scripts/build_share_fonts.py`, with `widths.json` for measuring)

- `recap_cards.py` - The season recap's cards (1080x1920): one function per card, the same SVG for the page and the shared image. Groups in class `an` move in on the page (`static/recap.css`); `--i` is a group's turn. All cards sit in one page, so ids in them must be unique
- `art/` - Drawings for the recap, generated: the Bay, ferry and trains by `scripts/build_recap_art.py` (rerun it after changing the Bay), the destination signs' words by `scripts/build_sign_words.py` (outlines of ten words only; the font, Fran Sans, isn't in the repo, so a new rider sign needs it at hand)

### Authentication (`src/clippertv/auth/`)
- `crypto.py` - CredentialEncryption (Fernet encryption for Clipper credentials)

### Web UI (`src/clippertv/web/`)
- `main.py` - FastAPI app: CSRF middleware, static files, routers
- `deps.py` - Shared dependencies (`get_user_store`, `get_queries`); tests swap them via `app.dependency_overrides`
- `cf_access.py` - Verifies Cloudflare Access JWTs (signature, audience, issuer)
- `warm.py` - A thread per web container on Modal, beating every 10 s: keeps a database connection open, and reads every rider's dashboard numbers into memory (`QueryLayer.snapshot`) at start and after a rebuild, so nobody's page load does. Its event is `warm`; a failure there never pages
- `same_origin.py` - Refuses cross-site POST/DELETE (CSRF) via `Sec-Fetch-Site` / `Origin`
- `auth.py` - `current_user` / `require_auth` dependencies (verify the Access token, read the user and their cards in one round trip, create the user on first sign-in). Routes are sync `def`s, so blocking DB calls run in FastAPI's thread pool
- `auth_routes.py` - "Not signed in" page and logout (ends the Access session)
- `race_routes.py` - Personal race links. The one a rider shares is `/race/<handle>/<code>` (`users.race_code`, random, new when the link is turned back on; a new handle keeps it): whoever taps Race there is racing at once (`join_race()`), since being sent it is the owner's yes, and the owner is told (`comparison_shares.owner_told`). The rest is about `/race/<handle>` (`users.handle`, unique), which every link sent before Dec 2026 is. Every rider has one from the start (`rider`, `rider2`), renamed to their first name when they give it (`set_first_name()`: `sam`, then `sam2`, `sam3`; asked in the Connect Clipper form, or on the race page for someone who came by a link), and can change it or turn it off in Settings (`handle` NULL = off). Handles are guessable, so without the code the page only lets a friend *ask*, and never shows the code: it files a pending `comparison_shares` row (`via_handle` set) that the owner accepts, prompted by a dashboard banner with Accept and Decline (`/race-asks/<id>`; the standings open once the last ask is answered, and a friend without rides yet is named under them); whoever asked gets a notice once it's accepted (`comparison_shares.told`). The dashboard's "Send race link to friends" buttons (`invite_link` in `partials/_race.html`) share the link, or say "Copy race link" and copy it where there's no share sheet; with the link off they open Settings. The page works signed out (the owner's first name or handle, never anything from their email; link preview tags); signing up goes through `/login?race=<handle>`, which returns there. Whoever asked by link isn't shown the owner's email. Friends come by link or from people you may know (inviting by email went in Dec 2026; the pending rows it left can still be answered). The handle is kept out of the request log
- `people_routes.py` - "People you may know" (`partials/people.html`, under the standings and on the race page after joining): friends' friends by first name, never further. Names go both ways: only riders with `users.name_shown` are listed, and only they see the list; everyone is asked once (dashboard banner or race page) and Settings has the switch. Picking someone files a pending share (`kind = 'pick'`); two people who picked each other race. A pick isn't a banner, it says "Wants to race you" in the list, with Accept. Shares of kind `link` and `pick` never show anyone's email; `ask` shows the asker's to the owner
- `settings_routes.py` - Settings: three sections (Rides, Friends, Account) on one page, whose rows show their status and fold the rest away. `static/settings.js` opens the row a link points to (`/settings#bank-cards`). Each card is listed under its source (Clipper, bank card, Lyft Bike). Connect or disconnect Clipper, card rename/hide, delete account (removes the user, cards, shares and the rides of cards no other user has). Clipper logins from the web are capped per user and overall (`clipper_limit.py`)
- `templates/partials/welcome.html` - What `/` shows before there are rides: the Connect Clipper form for someone new (they never have to find Settings), the import's progress (`import_line.html`, a train running back to 2023, placed by `_import_line()`), or what went wrong. When the import ends, `dashboard.js` shows the page's `#import-done` template. While one is running, the headline isn't compared with a month that's only partly in
- `routes.py` - Dashboard and API endpoints (reads `monthly_totals` through queries). The headline compares month to date (same days last month) while the data's last fetch falls inside the latest month, whole months otherwise. The top of the page has a switch (`_top_views()`: month, year, all time; in January the year is last year) that every number but the streak follows: all three come with the page, stacked in one spot so switching doesn't move it. The third box is Lyft Bike for someone who rode one this month or last, transfer savings otherwise. "Clipper rides through" is the day before the last fetch, or a newer Clipper ride's day (`covered_through()`). Sources go stale separately: a bank card is compared only up to its last upload (`last_month_end()`), and tapping the date lists each source. The page renders everything (chart data, rides panel, tables) in one response from a handful of batched queries; each query is a round trip to Turso, so keep new reads batched (`freshness()`, `totals_for_spans()`). Dashboard and Settings each take two once warm: who's signed in, then everything else (`read_all()`); tests hold them to it. Long tables come with their first 8 rows (`data-partial`); `dashboard.js` fetches the whole one from `/partials/table/<id>` as "Load more" nears the screen. `/api/freshness` gives a per-rider `version` that the open dashboard polls (5 s during an import or a pending upload rebuild, 60 s otherwise, only while visible, idle after 30 min); on change `dashboard.js` fetches the page again and swaps in only the parts that differ (`LIVE_PARTS`), keeping scroll, tab, chart settings and filters. A new section with rider data goes in that list. Its `banners` key does the same for something new to tell the rider: page banners all live in `partials/banners.html` and are for things the rider should act on; the result of a click shows beside the control instead
- `rides.py` - Rides feed (an estimated Lyft Bike fare shows as `~$x` with "Estimated"): `/api/rides` (JSON) and `/partials/rides` (HTMX panel), filtered by period, category (`Other` = modes the charts fold away), stop, card, line (`line=AC Transit:6`) and station pair (`trip=a|b`), paged by cursor (25 a page). Unfiltered, it opens on the last 2 days that had rides (at most 8). Every "Load more" list on the dashboard (rides, routes, by year, by month) opens with `TABLE_ROWS` (8) rows and adds `MORE_ROWS` (25), both in `templating.py`. A filter form (mode, year, month, card, stop) sits on top. Table cells, the page's totals, the news strip and stops open it via `data-rides` (transit totals with the `All transit` category, so the list matches the number; from a table below, it offers the way back), and so does clicking a chart bar with a mouse (a tap only shows the month's breakdown)
- `rider_colors.py` - `rider_color(n)`: a color per line on the Race tab: the viewer is always gold, five more picked by hand, then each one the least like those before it
- `share.py` - `/partials/share` (the Share dialog's choices: five lines a year, plus the one its `key` asks for, and Lyft Bike last) and `/share.png?key=` (signed in, own rides only, never cached). The name on an image is the display name, never the email. The dashboard's share icons (`partials/_share.html`) open the dialog at a key via `data-share-image`; `data-share` is the race link's own button. `dashboard.js` fetches the image when it's picked, so the phone's share sheet can open on the tap
- `recap.py` - `/recap/<year>`, the season recap as cards to tap through (`templates/recap.html`, a page of its own; `static/recap.js` turns the cards and shares them), and `/recap/<year>/<card>.png`. Signed in, own rides only. The dashboard links to it from a strip in December and January (`partials/recap_strip.html`, closed with `recap:<year>` in `users.news_seen`) and under By year
- `static/` - `dashboard.js`, `style.css`, `vendor/` (Chart.js, htmx, served by the app, not a CDN). `static_files.py` caches `?v=` fingerprinted files for a year
- `templates/` - Jinja2 templates with Chart.js and HTMX
- `templates/partials/bay_svg.html` - The Bay illustration on the dashboard and sign-in page. Generated: edit `scripts/build_bay_scene.py`, run it, commit both. Stacked SVG layers, so what moves is slid by the compositor and not repainted; colors are the `--bay-*` variables in `style.css` (day and night).

### Logging (`src/clippertv/logs.py`)
One logger and **wide events**: each
unit of work emits one structured line when it ends, not a trail of messages. `logs.event(name)`
opens one (timed; an exception marks it `outcome=error` with the traceback); code underneath adds
to the open event with `logs.annotate()` / `logs.incr()` / `logs.fail()`. Events: `request` (one
per web request, from `web/request_log.py`; `request_id` is Cloudflare's `cf-ray`; the route's
pattern, status, `user_id`, query parameter names only), `ingest.run`, `ingest.user` (one per
fetch attempt), `ingest.cron` (what the health check was told), `import.retry`, `backup`, `growth.check`, `rebuild`, `keep_warm`, `warm`, `email.run`, `email.import`,
`lyft.import`, `stations.refresh`. `Database` counts `db.statements` / `db.ms` onto whatever
event is open. Every line carries `service`, `environment` (production/preview/local),
`commit` (`GIT_COMMIT`, baked into the Modal image at deploy), `region` and `instance`.
Each process calls `logs.configure(service)` once. JSON lines, or `key=value` text on a terminal
or with `LOG_FORMAT=text`. Three levels: info, warning for trouble the code got past
(`logs.trouble(field, exc)`), and error for something that needs a look. `logs.EVENTS` lists every
event's name, and a test holds the code to it. An exception goes in a log only through
`logs.describe(exc)`, which leaves out what its text can quote (URLs, emails, card numbers, a
cell of a CSV); events do that by themselves.
CLI reports (`clippertv-migrate`, `clippertv-stations check`) print for a person, not logs.
**Paging** (`paging.py`): in production, an outermost event that ends in error (a 5xx request,
the ingest cron, a rebuild or first import on its own), or one during which `logs.error` was
called, POSTs the event to the "ClipperTV on-call" scheduled task's API trigger (`ONCALL_URL`,
`ONCALL_TOKEN`), which starts a thread in the project to diagnose it and open a fix PR. Same
error at most once an hour per container; nothing pages when they're unset, in the preview or
locally.

### Configuration (`src/clippertv/config.py`)
- `AppConfig` - App settings (transit categories, colors)
- `EnvConfig` - Environment variables (DB, JWT, encryption keys)

### Identity Model
Sign-in is handled by **Cloudflare Access** in front of `clippertv.app`; the app has no passwords of its own. Each request carries a signed Access JWT (`Cf-Access-Jwt-Assertion` header / `CF_Authorization` cookie), which the app verifies and maps to a user by email, creating the user on first visit. Users then connect their Clipper account in Settings: the clippercard.com credentials are validated against Clipper, stored encrypted, and used by the daily ingest. Each user can have multiple cards; the dashboard is scoped to the authenticated user's cards. Local dev without Access: set `DEV_AUTH_EMAIL` to act as that user.

### Identifier Conventions
- **account_number** (long, e.g. `100000000002`): canonical Clipper account ID, stored in `trips.account_number` and `clipper_cards.account_number`. This is the join key.
- **card_serial** (short, e.g. `1200000001`): physical card serial number. Only statement rows carry it (`raw_statement.card_serial`), filed under an account number.
- **card_name** (display, e.g. `Card 1`, `Work`): the card's label, stored in `clipper_cards.card_name`. A card still called "Card N" takes its nickname at Clipper; a name given here stays. It names a card, never a person: whose rides they are comes from `clipper_cards.user_id`.
- **hidden**: a hidden card keeps its stored rides but is left out of the dashboard, and the import won't re-add it.

### Key Environment Variables
Required in `.env`:
- `TURSO_DATABASE_URL` - Database URL
- `TURSO_AUTH_TOKEN` - Database auth token
- `CF_ACCESS_TEAM_DOMAIN` - Access team domain, e.g. `myteam.cloudflareaccess.com`
- `CF_ACCESS_AUD` - The Access application's Audience (AUD) tag
- `DEV_AUTH_EMAIL` - Local dev only, used when the two above are unset
- `ENCRYPTION_KEY` - For credential encryption (generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)

## Deployment

Hosted on **Modal** (serverless; warm by day, scale-to-zero overnight). Entry point: `modal_app.py` (repo root):
- `dashboard` — the FastAPI dashboard as an ASGI app with one warm container (`min_containers=1`),
  in `us-west` next to the Turso database (AWS us-west-2): each query is ~160 ms from us-east.
  Requests enter Modal in us-west too (`routing_region`, fixed at first deploy, which is why
  it replaced the old `web` function). The Worker fetches
  `kavwad--clippertv-dashboard.us-west.modal.run`. `rebuild` runs in us-west too. Placement
  within us-west varies (4-75 ms per query), so dashboard reads are remembered per rebuild
  (`QueryLayer.snapshot`).
- `keep_warm` — cron at 00:00 and 06:00 `America/Los_Angeles` that sets `dashboard`'s warm pool to 0
  overnight and back to 1 in the morning (a deploy resets it to 1). Hours are
  `WARM_START_HOUR` / `WARM_END_HOUR` in `modal_app.py`.
- `ingest` — daily cron (`modal.Cron`, 05:00 `America/Los_Angeles`) calling `run_ingestion(days=7)`,
  with logins spaced ~20 s apart. On Mondays (or `modal run modal_app.py::ingest --weekly`) it
  reads 65 days instead and retries users flagged `needs_reauth`, who are skipped on other days
  so a wrong password isn't tried every morning. A first-time Clipper failure pings the health
  check as success; a repeat, or any other error, pings `/fail`.
- `first_import` — in us-west, since rebuilds along the way are most of its time; not scheduled; spawned by Settings when a user connects Clipper, imports
  their history back to 2023 (one at a time, `max_containers=1`).
- `retry_empty_imports` — every 15 minutes, starts `first_import` again for a new rider whose
  whole history came back empty.
- `rebuild` — not scheduled; rebuilds the derived tables by hand.

- `emails` — cron at 08:00 and 09:00 `America/Los_Angeles`; `import_email` is spawned by `first_import` (see Emails).
- `backup` — daily cron at 06:00 `America/Los_Angeles`, after the ingest (see Backups).

**Backups** (`src/clippertv/data/backup.py`): the whole database, every night, to the private R2
bucket `clippertv-backups` as `clippertv/<UTC time>.db.gz.enc`: an SQLite file, gzipped and
encrypted with `ENCRYPTION_KEY` before it's uploaded. **Keep a copy of `ENCRYPTION_KEY` outside
Modal**: without it no backup can be read; if it's ever rotated, keep the old one 30 days. Bucket
rules (not the code) delete a backup after 30 days and stop anyone changing or deleting one in its
first 29. Settings tells riders about the 30 days, so change both together. A failure pages and
pings `HEALTHCHECK_URL` `/fail`. The bucket's credentials are in their own Modal secret,
`clippertv-backup`, which only `backup` and `modal_restore.py` get.

To restore:
1. `uv run modal run modal_restore.py --date 2026-12-19` (`--list` to see them; no date is the
   newest) writes a plain SQLite file to `backups/`. If Modal is down, download the object from the
   Cloudflare dashboard instead; `clippertv-restore` decrypts it with `ENCRYPTION_KEY` in `.env`.
2. A few lost rows: open the file with `sqlite3` and copy them back. Everything: make a new Turso
   database, then `RESTORE_AUTH_TOKEN=... uv run clippertv-restore backups/<file> --into
   libsql://<new-db>` (it refuses a database that isn't empty), point `TURSO_DATABASE_URL` and
   `TURSO_AUTH_TOKEN` in the `clippertv` secret (and `clippertv-preview`'s) at it, and redeploy.
3. Delete again anyone who deleted their account since that backup: step 1 lists the users who
   aren't in the newest one.
4. Delete the file in `backups/`: it's everyone's rides in the clear.

Try a restore now and then, into a scratch database (a local `sqld` works too).

**Preview** (`modal_preview.py`, Modal app `clippertv-preview`): any branch's dashboard on the
real data, read-only, at `https://preview.clippertv.app` (Kaveh only, its own Access app). Deploy
with Actions > Preview > Run workflow (pick the branch); one preview at a time. Dashboard only: no
crons, no warm container. Its secret `clippertv-preview` has a read-only Turso token and its own
`ENCRYPTION_KEY` (stored Clipper passwords stay unreadable), plus `CF_ACCESS_TEAM_DOMAIN`,
`CF_ACCESS_AUD` (the preview's Access app) and `APP_URL`. `CLIPPERTV_PREVIEW=1` shows a banner and
stops `clippertv.jobs.spawn()` from starting production's functions. Pages must not write on GET,
or they fail there. A branch with a new migration can't be previewed before it ships.
The site Worker's source is `workers/site-proxy/worker.js` (hostname → Modal origin).

The app lives in the `kavwad` Modal workspace, not the CLI's global default profile:
`.envrc` (direnv) and `.claude/settings.json` set `MODAL_PROFILE=kavwad`.

```bash
uv run modal run modal_migrate.py       # apply pending DB migrations (CD does this first)
uv run modal deploy modal_app.py        # deploy all functions
uv run modal run modal_app.py::ingest   # one-off ingest (e.g. backfill a gap)
uv run modal run modal_app.py::ingest --only kavwad   # one user only
```

- **Image**: built from `pyproject.toml` + `uv.lock` via `uv_sync()`; the `clippertv`
  source is mounted with `add_local_dir("src", "/root/src")` + `PYTHONPATH=/root/src`
  (uv_sync installs deps but not the local package).
- **Secrets**: a Modal secret named `clippertv` supplies `TURSO_DATABASE_URL`,
  `TURSO_AUTH_TOKEN`, `ENCRYPTION_KEY`, `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`, `APP_URL`, `INBOUND_SECRET`
  (shared with the tap-email Worker) (+ optional `HEALTHCHECK_URL`, `RESEND_API_KEY` (sending only), and `ONCALL_URL` /
  `ONCALL_TOKEN` for paging). `clippertv-backup` holds `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`,
  `R2_SECRET_ACCESS_KEY` (a token for that one bucket) and `R2_BUCKET`.
- **Public URL**: `https://clippertv.app` via a Cloudflare Worker reverse
  proxy (Modal gates custom domains behind a paid plan; the Worker fetches the
  `*.modal.run` origin so SNI/Host are correct and rewrites redirect headers).
  Cloudflare Access protects that hostname and handles sign-in; the Worker
  forwards Access's JWT header to Modal, and the app rejects requests without a
  valid one (so hitting `*.modal.run` directly gets the "not signed in" page).
  Public path overrides in that Access app let chat apps unfurl links and riders
  unsubscribe from emails (`/email/*`): `/` (exact), `/static/*` and `/race/*` (without the last, race links still
  work, but friends see Access's sign-in page first). Signed out, `/` answers 200 with the signed-out
  page and its link preview tags (`og:*`, `twitter:card` in `base.html`); its
  "Tap on" goes to `/login`, which Access still protects. Signed in, the
  browser's `CF_Authorization` cookie still identifies the user on `/`. The
  preview image is `static/og-card.jpg` (`og-race.jpg` for race links), rendered from `scripts/og-*.html`
  by `scripts/render_og_card.py`. The home screen icon (`apple-touch-icon.png`,
  plus `icon-192/512.png` in `manifest.webmanifest`) is rendered from
  `scripts/app-icon.html` by `scripts/render_app_icon.py`.
  `APP_URL` must be the public URL: it is the login page's "Tap on" link and the
  trusted origin for state-changing requests. The old `transit.kavehwaddell.com`
  only 301-redirects to `clippertv.app` (a Cloudflare redirect rule, outside Access).
- **CI** (`.github/workflows/ci.yml`, on every push to `main` and every PR that isn't a
  draft): `scripts/check.py`, and a `uv audit` that fails a change only on advisories it
  adds. They are two jobs, `test` and `audit`, because main's ruleset requires both by name. Dependabot (`.github/dependabot.yml`, weekly on Mondays)
  opens uv and GitHub Actions bumps; minor/patch PRs auto-merge once CI is green
  (a fix someone pushed to one included), majors wait for review. `audit.yml` runs daily and keeps one `security-audit`
  issue open while main's lock has known advisories.
- **Schema**: the web app never creates or alters tables. Migrations in
  `src/clippertv/data/migrations/` are applied by `modal_migrate.py` (CD runs it
  before each deploy) or locally by `uv run clippertv-migrate`.
- **CD**: `.github/workflows/deploy.yml` migrates, then runs `modal deploy`, after CI passes on a
  push to `main` (or by hand via workflow_dispatch). It ships the newest commit that has passed,
  whichever CI run finished last. Deploys queue rather than cancel each other. Needs `MODAL_TOKEN_ID` /
  `MODAL_TOKEN_SECRET` GitHub secrets. Dependabot auto-merges don't trigger a
  deploy; they ship with the next push.

## Code Style
- **Imports**: stdlib → third-party → local
- **Types**: Always use type hints
- **Models**: Use Pydantic
- **Naming**: snake_case (variables/functions), CamelCase (classes)
- **Line length**: Max 88 characters

## Testing
- Scenarios: `tests/scenarios.py` is the list of situations the dashboard has to get right (no Lyft Bike, January, first month, tied race, five-digit totals, ...), each a made-up rider on a set day. `tests/web/test_scenarios.py` loads them all. After changing how the dashboard looks, run the script and look at the pictures (also `--width 340` and `--width 1280`); when a new "what about someone who..." comes up, add it there
- Scheduler: `tests/scheduler/` (service, CLI). After changing the import, run `uv run python -m tests.scheduler.import_simulation 100`: months of daily runs for made-up riders against a Clipper that fails, sends blanks by mistake, posts late and goes down, reporting any ride that never arrived. Add each new way Clipper misbehaves to it
- Data: `tests/data/` (schema, queries)
- Analytics: `tests/analytics/` (pass costs, categories, comparison, summary)
- Emails: `tests/mail/` replays the scenarios and email stories a morning at a time (`replay.py`); add one for every "what if someone...". `python -m tests.mail.pictures` (with playwright) draws each email
- Ingest: `tests/ingest/` (CSV parsing, pipeline)
- Auth: `tests/test_auth.py` (encryption), `tests/web/` (Cloudflare Access)
- User store: `tests/test_user_store.py`
- Use pytest fixtures for DB client, auth service, crypto
