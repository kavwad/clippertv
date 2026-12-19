# ClipperTV

See where your [Clipper card](https://www.clippercard.com) takes you: rides and
spending by month and by agency, a list of every ride, and what free transfers
saved you.

**[transit.kavehwaddell.com](https://transit.kavehwaddell.com)**

![The ClipperTV dashboard, with sample rides](.github/screenshot.jpg)

## Use it

1. Ask [Kaveh](https://github.com/kavwad) to add your email. The site is invite-only.
2. Open [transit.kavehwaddell.com](https://transit.kavehwaddell.com) and sign in
   with the code it emails you.
3. In **Settings**, enter the email and password you use on clippercard.com.

Your rides load early each morning. The first load covers the past week, and the
next Monday fills in the two months before that. Tap a bar in a chart to see the
rides behind it. In Settings you can rename or hide cards and compare your riding
with a friend's.

Your Clipper password is stored encrypted and used only to download your ride
history from clippercard.com.

---

The rest of this page is for running your own copy.

## Run your own

ClipperTV is a Python web app. It signs in to clippercard.com as each user,
downloads their ride history, and turns it into the dashboard.

Before you start:

- **Clipper has no API.** If clippercard.com changes, downloads stop working until
  the code catches up. Clipper also turns away some non-US IP addresses, so run it
  in the US.
- **You hold other people's Clipper passwords** if you invite anyone. They're
  encrypted with a key only your deployment has.

### On your computer

You need [uv](https://docs.astral.sh/uv/) and a Clipper account.

```bash
git clone https://github.com/kavwad/clippertv.git
cd clippertv
uv sync
cp .env.example .env
```

In `.env`, set `ENCRYPTION_KEY` (the file shows how to make one) and set
`DEV_AUTH_EMAIL` to your email. The example points at a local database file, so you
don't need a Turso account to try it. Then:

```bash
uv run clippertv-migrate                          # create the tables
uv run uvicorn clippertv.web.main:app --reload    # http://localhost:8000
```

Connect Clipper in Settings, then load your rides:

```bash
uv run clippertv-ingest --days 65
```

Run it again whenever you want new rides; it skips ones already stored. For older
history, download CSVs from clippercard.com and load them with
`uv run clippertv-ingest --file *.csv`.

### Online

The hosted copy runs on [Modal](https://modal.com) with a
[Turso](https://turso.tech) database, behind
[Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/policies/access/)
for sign-in. All three have free tiers big enough for a household.

**Database.** Create a Turso database and token:

```bash
turso db create clippertv
turso db show clippertv --url        # TURSO_DATABASE_URL
turso db tokens create clippertv     # TURSO_AUTH_TOKEN
```

**Sign-in.** You need a domain on Cloudflare. In
[Cloudflare One](https://one.dash.cloudflare.com), add a self-hosted Access
application for your hostname (say `transit.example.com`), allow the emails you
want, and turn on the One-time PIN login method. Note the application's Audience
(AUD) tag and your team domain (`yourteam.cloudflareaccess.com`).

**Modal.** Run `uv run modal setup`. Remove the `MODAL_PROFILE` line from `.envrc`
and `.claude/settings.json`; it points at the maintainer's workspace. Then create a
secret named `clippertv`, set up the database and deploy:

```bash
uv run modal secret create clippertv \
  TURSO_DATABASE_URL=... TURSO_AUTH_TOKEN=... ENCRYPTION_KEY=... \
  CF_ACCESS_TEAM_DOMAIN=yourteam.cloudflareaccess.com CF_ACCESS_AUD=... \
  APP_URL=https://transit.example.com
uv run modal run modal_migrate.py
uv run modal deploy modal_app.py
```

That gives you the dashboard and a download of everyone's rides at 5am Pacific each
day. To download the last two months now, run
`uv run modal run modal_app.py::ingest --weekly`.

**Hostname.** Access only protects traffic that passes through Cloudflare, so your
hostname has to lead to the `modal.run` URL that `modal deploy` printed. On a paid
Modal plan, add it as a custom domain. Otherwise, put a Cloudflare Worker on the
hostname that fetches the same path from the `modal.run` URL and passes the request
headers through unchanged. The app turns away any request without a valid Access
token, so the bare `modal.run` URL shows only a sign-in prompt.

**Optional.**

- Set `HEALTHCHECK_URL` to a [healthchecks.io](https://healthchecks.io) ping URL to
  hear when a daily download fails.
- To deploy on every push to `main`, add a Modal token to your GitHub repository as
  the secrets `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`.
- The dashboard keeps one server running from 6am to midnight so it opens fast,
  which costs a few dollars a month. To let it sleep, remove `min_containers=1`
  and the `keep_warm` function from `modal_app.py`. The first visit after a quiet
  spell then takes a few seconds.

### Settings

| Variable                | What it's for                                                |
| ----------------------- | ------------------------------------------------------------ |
| `TURSO_DATABASE_URL`    | Database. A `file:` path works locally.                      |
| `TURSO_AUTH_TOKEN`      | Database token. Any value works for a local file.            |
| `ENCRYPTION_KEY`        | Encrypts Clipper passwords. Lose it and everyone reconnects. |
| `CF_ACCESS_TEAM_DOMAIN` | Cloudflare Access team domain. Set both of these or neither. |
| `CF_ACCESS_AUD`         | Cloudflare Access application's AUD tag.                     |
| `APP_URL`               | Your public URL.                                             |
| `DEV_AUTH_EMAIL`        | Local only: signs you in as this email.                      |
| `HEALTHCHECK_URL`       | Optional healthchecks.io ping URL.                           |

## How it's built

FastAPI, Jinja, HTMX and Chart.js, with no JavaScript build step. Downloads are
stored exactly as Clipper sends them, then rebuilt into rides and monthly totals.
If you want the data more than the dashboard:

- `src/clippertv/ingest/clipper.py` signs in to clippercard.com and downloads CSVs.
  `uv run clipper-download --email you@example.com` saves them to files, no
  database needed.
- `src/clippertv/derive/` turns raw rows into rides, journeys and monthly totals.
- `src/clippertv/stations/` has Bay Area stations, the distances between them and
  published fares, built from public GTFS feeds.

[CLAUDE.md](CLAUDE.md) has the full architecture. To run the tests and checks:

```bash
uv run pytest && uv run ruff check . && uv run ty check
```

## License

[MIT](LICENSE). Not affiliated with Clipper or the Metropolitan Transportation
Commission.
