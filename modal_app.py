"""Modal deployment entrypoint for ClipperTV.

The only Modal-specific module in the repo. Everything it needs lives in the
portable ``clippertv`` package; this file just wires these workloads onto Modal:

- ``web``   — the FastAPI dashboard as an ASGI app, kept warm by day.
- ``keep_warm`` — cron that drops the dashboard's warm container overnight.
- ``ingest`` — the monthly Clipper ingestion as a native scheduled function.

Deploy:   uv run modal deploy modal_app.py    # CI does this on push to main
Spike:    uv run modal run modal_app.py::ingest    # one-off ingest, no schedule
Secrets:  a Modal secret named "clippertv" supplies TURSO_DATABASE_URL,
          TURSO_AUTH_TOKEN, ENCRYPTION_KEY, CF_ACCESS_TEAM_DOMAIN, CF_ACCESS_AUD
          (+ optional APP_URL,
          HEALTHCHECK_URL); create or edit it in the Modal dashboard.
"""

import os

import modal

app = modal.App("clippertv")

# uv_sync installs the dependencies from pyproject.toml + uv.lock, but not the
# local clippertv project itself. We mount the src/ tree and put it on
# PYTHONPATH: this makes `import clippertv` work and carries the non-Python web
# assets (templates/static) inline, so Path(__file__).parent resolves correctly.
# (.env must precede the local-dir mount — copy=False mounts are applied last.)
image = (
    modal.Image.debian_slim(python_version="3.13")
    .uv_sync()
    .env({"PYTHONPATH": "/root/src"})
    .add_local_dir("src", "/root/src")
)

clippertv_secret = modal.Secret.from_name("clippertv")


@app.function(
    image=image,
    secrets=[clippertv_secret],
    # US regions only: the dashboard calls Clipper too (signup, card refresh),
    # and an Amsterdam address was refused by Clipper (see ingest below).
    region="us",
    # Keep one container warm so the first visit doesn't wait for a cold start.
    # `keep_warm` (below) drops this to 0 overnight; a deploy resets it to 1.
    min_containers=1,
    # Above the warm one, extra containers scale to zero when idle; one
    # container fields many concurrent requests.
    scaledown_window=300,
)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def web():
    # Imported inside the container, not at deploy time.
    from clippertv.web.main import app as fastapi_app

    return fastapi_app


# Pacific hours (24h clock) when the dashboard stays warm. Outside them it
# scales to zero, so a midnight-to-6am visit pays the usual cold start.
WARM_START_HOUR = 6
WARM_END_HOUR = 0  # midnight


@app.function(
    image=image,
    # At the start and end of the warm window, Pacific time.
    schedule=modal.Cron(
        f"0 {WARM_END_HOUR},{WARM_START_HOUR} * * *", timezone="America/Los_Angeles"
    ),
)
def keep_warm() -> int:
    """Set the dashboard's warm pool for the time of day: 1 by day, 0 at night."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    hour = datetime.now(ZoneInfo("America/Los_Angeles")).hour
    warm = 0 if WARM_END_HOUR <= hour < WARM_START_HOUR else 1
    modal.Function.from_name("clippertv", "web").update_autoscaler(min_containers=warm)
    print(f"{hour:02d}:00 Pacific: dashboard min_containers={warm}")
    return warm


@app.function(
    image=image,
    secrets=[clippertv_secret],
    # Monthly: 08:00 Pacific on the 1st. The 65-day lookback (below) covers the
    # previous two months, so if one run fails (or one account errors) the next
    # run still backfills the missed month; trip_id dedup absorbs the overlap.
    # NOTE: when a staging environment is added later, gate this schedule so a
    # staging deploy does not double-ingest into the shared Turso DB.
    schedule=modal.Cron("0 8 1 * *", timezone="America/Los_Angeles"),
    # Keep the ingest in US regions. Unpinned, Modal placed a run in Amsterdam
    # (Azure), whose address got a 403 from Clipper's login page; 30 probes from
    # US regions and default placement all got 200. Narrows where it runs, so it
    # is not a guarantee. Broad-region pinning costs 1.15x on a ~1 min job.
    region="us",
    # Generous ceiling: accounts run serially, each 65-day pull is three CSV
    # requests with up to 3x60s retries, and Modal bills only actual runtime.
    timeout=3600,
)
def ingest() -> dict[str, int]:
    from clippertv.scheduler.service import run_ingestion

    healthcheck = os.environ.get("HEALTHCHECK_URL")
    try:
        results = run_ingestion(days=65, output_dir="/tmp/downloads")
    except Exception as e:
        # Exception type only: its message can carry DB URLs or row data, and
        # the ping goes to a third-party service. Modal's log has the traceback.
        _ping(healthcheck, "/fail", f"ingest crashed: {type(e).__name__}")
        raise

    total_new = sum(r.new_rows for r in results)
    failures = [r for r in results if r.error]
    head = (
        f"ingest complete: {len(results)} account(s), "
        f"{total_new} new row(s), {len(failures)} failure(s)"
    )
    print(head)
    for r in failures:
        print(f"  FAILED {r.account}: {r.error}")

    # Ping success, or /fail if any account errored. The summary goes in the
    # ping body so healthchecks.io keeps each run's outcome after Modal's logs
    # expire. It carries account errors (our own messages about Clipper) but not
    # account emails, since healthchecks.io is a third-party service.
    summary = "\n".join([head] + [f"  FAILED: {r.error}" for r in failures])
    _ping(healthcheck, "" if not failures else "/fail", summary)

    return {
        "accounts": len(results),
        "new_rows": total_new,
        "failures": len(failures),
    }


# One-time history backfill. The statement files hold personal trip history, so
# they never go in the repo: upload them to this Volume with a manifest.json
# saying which account each file belongs to, then call the deployed function:
#
#   [{"kind": "statement", "file": "card-1.csv", "account": "100000000002"},
#    {"kind": "monthly", "file": "data_k.csv", "account": "100000000002"}]
#
#   modal.Function.from_name("clippertv", "backfill").remote()
#
# "statement" files are what `clippertv-backfill parse-statement` writes from
# Card Transaction History PDFs; "monthly" files are old-app monthly-statement
# CSVs. Loading is idempotent, so running it twice adds nothing.
backfill_volume = modal.Volume.from_name("clippertv-backfill", create_if_missing=True)


@app.function(
    image=image,
    secrets=[clippertv_secret],
    volumes={"/backfill": backfill_volume},
    timeout=900,
)
def backfill() -> list[str]:
    import json
    from pathlib import Path

    from clippertv.data.db import get_database
    from clippertv.ingest.backfill import (
        load_monthly,
        load_statement,
        read_monthly_csv,
        read_statement_csv,
    )

    data = Path("/backfill")
    db = get_database()
    report = []
    for entry in json.loads((data / "manifest.json").read_text()):
        path = data / entry["file"]
        if entry["kind"] == "statement":
            new = load_statement(db, read_statement_csv(path), entry["account"])
        elif entry["kind"] == "monthly":
            rows = read_monthly_csv(path, entry.get("name"))
            new = load_monthly(db, rows, entry["account"])
        else:
            raise ValueError(f"unknown kind: {entry['kind']}")
        report.append(f"{entry['file']}: {new} new row(s)")
        print(report[-1])

    from clippertv.derive.rebuild import rebuild

    built = rebuild(db)
    report.append(f"rebuilt from {len(built.boardings)} boardings")
    print(report[-1])
    return report


@app.function(image=image, secrets=[clippertv_secret], timeout=900)
def rebuild() -> int:
    """Rebuild the derived tables by hand (the ingest does it after each run)."""
    from clippertv.data.db import get_database
    from clippertv.derive.rebuild import rebuild as run_rebuild

    built = run_rebuild(get_database())
    print(f"rebuilt from {len(built.boardings)} boardings")
    return len(built.boardings)


def _ping(base_url: str | None, suffix: str, body: str) -> None:
    """Best-effort healthchecks.io ping; never raises, but says when it fails."""
    if not base_url:
        print("HEALTHCHECK_URL not set; skipping health-check ping")
        return
    import requests

    try:
        resp = requests.post(f"{base_url}{suffix}", data=body.encode(), timeout=10)
        resp.raise_for_status()
    except Exception as e:
        print(f"health-check ping failed: {type(e).__name__}: {e}")
