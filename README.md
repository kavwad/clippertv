# ClipperTV

Transit dashboard for Bay Area Clipper card riders. Download your transaction history, visualize spending patterns, and compare usage across cards.

## Features

- **CSV ingestion** from clippercard.com, stored exactly as Clipper delivers it
- **Interactive dashboard** with Chart.js visualizations and HTMX interactions
- **Multi-user auth** with per-user Clipper card management
- **Scheduled ingestion** monthly on Modal (or on demand via CLI)

## Quick Start

```bash
# Install
uv sync

# Set up environment
cp .env.example .env  # then fill in values

# Run dashboard
uv run uvicorn clippertv.web.main:app --reload --host 0.0.0.0

# Download and ingest transactions
clipper-download --last-month --ingest

# Scheduled ingestion (all accounts, last 30 days)
uv run clippertv-ingest --days 65 -v
```

## Deployment

Runs on [Modal](https://modal.com) (serverless, scale-to-zero) via `modal_app.py`:
the FastAPI dashboard as an ASGI app, plus a monthly ingestion cron. Served at
`https://transit.kavehwaddell.com` through a Cloudflare Worker reverse proxy.
Pushes to `main` auto-deploy via GitHub Actions.

```bash
uv run modal deploy modal_app.py        # deploy
uv run modal run modal_app.py::ingest   # one-off ingest
```

See [CLAUDE.md](CLAUDE.md#deployment) for image/secret/CI details.

## Project Structure

```
clippertv/
├── src/clippertv/
│   ├── ingest/            # CSV download, raw storage, one-time statement backfill
│   ├── data/              # Models, Turso storage, DB client, user store, migrations
│   ├── auth/              # Clipper credential encryption
│   ├── analytics/         # Pass costs, categories, comparison, summary
│   ├── scheduler/         # Platform-agnostic ingestion runner
│   ├── web/               # FastAPI app, auth middleware, routes, templates
│   └── config.py          # App and environment config
├── modal_app.py           # Modal deployment entrypoint (web + ingest cron)
├── modal_migrate.py       # Applies pending DB migrations on Modal (run before deploy)
├── tests/                 # Test suite
└── .env                   # Environment configuration
```

## Development

See [CLAUDE.md](CLAUDE.md) for development guidelines, commands, and architecture details.

```bash
uv run pytest              # Run tests
```
