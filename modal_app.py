"""Modal deployment entrypoint for ClipperTV.

The only Modal-specific module in the repo. Everything it needs lives in the
portable ``clippertv`` package; this file just wires these workloads onto Modal:

- ``dashboard`` — the FastAPI dashboard as an ASGI app, kept warm by day.
- ``keep_warm`` — cron that drops the dashboard's warm container overnight.
- ``ingest`` — the daily Clipper ingestion as a native scheduled function.
- ``backup`` — a nightly encrypted copy of the database in R2, after the ingest.
- ``retry_empty_imports`` — every 15 minutes, asks again for a history that came
  back empty.
- ``first_import`` — a new user's whole history, started when they connect Clipper.
- ``emails`` — the emails riders are due, every morning after the ingest.
- ``import_email`` — tells a new rider their first import is done.

Deploy:   uv run modal deploy modal_app.py    # CI does this on push to main
Spike:    uv run modal run modal_app.py::ingest    # one-off ingest, no schedule
          uv run modal run modal_app.py::ingest --weekly   # the long run
Secrets:  a Modal secret named "clippertv" supplies TURSO_DATABASE_URL,
          TURSO_AUTH_TOKEN, ENCRYPTION_KEY, CF_ACCESS_TEAM_DOMAIN, CF_ACCESS_AUD
          (+ optional APP_URL, HEALTHCHECK_URL,
          RESEND_API_KEY); create or edit it in the Modal dashboard. A second
          one, "clippertv-backup", supplies the backup bucket's R2_ACCOUNT_ID,
          R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and R2_BUCKET.
"""

import os
import subprocess

import modal

app = modal.App("clippertv")


def _commit() -> str:
    """The commit being deployed, so every log line can name it.

    A deploy asks git (not GITHUB_SHA: in deploy.yml that's the tip of main, which
    may not be the commit checked out). Inside a container the image's own
    GIT_COMMIT answers, so the image is defined the same way.
    """
    sha = os.environ.get("GIT_COMMIT")
    if sha or not modal.is_local():
        return sha or ""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return out.stdout.strip()


# uv_sync installs the dependencies from pyproject.toml + uv.lock, but not the
# local clippertv project itself. We mount the src/ tree and put it on
# PYTHONPATH: this makes `import clippertv` work and carries the non-Python web
# assets (templates/static) inline, so Path(__file__).parent resolves correctly.
# (.env must precede the local-dir mount — copy=False mounts are applied last.)
image = (
    modal.Image.debian_slim(python_version="3.13")
    .uv_sync()
    # GIT_COMMIT goes on every log line (clippertv.logs).
    .env({"PYTHONPATH": "/root/src", "GIT_COMMIT": _commit()})
    .add_local_dir("src", "/root/src")
)

clippertv_secret = modal.Secret.from_name("clippertv")
# Only the backup (and modal_restore.py) can reach the bucket.
backup_secret = modal.Secret.from_name("clippertv-backup")

# The Modal region nearest the Turso database (see `dashboard`).
DB_REGION = "us-west"


# The dashboard is served by `dashboard`, which the Cloudflare Worker fetches
# (kavwad--clippertv-dashboard.us-west.modal.run). It replaced `web`, routed
# through us-east, in Dec 2026.
_web_options = dict(
    image=image,
    secrets=[clippertv_secret],
    # Next to the database. Turso lives in AWS us-west-2 (Oregon) and every
    # query is a round trip to it: ~160 ms from Modal's us-east, 4-75 ms from
    # us-west (Dec 2026). A dashboard page makes several, so this is most of
    # its load time. A narrow region costs 1.75x instead of 1.15x for "us".
    # Still in the US: the dashboard calls Clipper too (signup, card refresh),
    # and an Amsterdam address was refused by Clipper (see ingest below);
    # Clipper's login page answered 200 from us-west.
    region=DB_REGION,
    # Keep one container warm so the first visit doesn't wait for a cold start.
    # `keep_warm` (below) drops this to 0 overnight; a deploy resets it to 1.
    min_containers=1,
    # Above the warm one, extra containers scale to zero when idle; one
    # container fields many concurrent requests.
    scaledown_window=300,
)


def _fastapi_app():
    # Imported inside the container, not at deploy time. The web app sets up
    # its logging itself (service "web").
    from clippertv.web.main import app as fastapi_app

    return fastapi_app


# Requests enter Modal in Oregon too, instead of the default Virginia, which
# saves a cross-country trip each way on every request. A routing region can
# only be set when a function is first deployed, hence the new name.
@app.function(**_web_options, routing_region=DB_REGION)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def dashboard():
    return _fastapi_app()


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

    from clippertv import logs

    logs.configure("keep_warm")
    hour = datetime.now(ZoneInfo("America/Los_Angeles")).hour
    warm = 0 if WARM_END_HOUR <= hour < WARM_START_HOUR else 1
    with logs.event("keep_warm", pacific_hour=hour, min_containers=warm):
        fn = modal.Function.from_name("clippertv", "dashboard")
        fn.update_autoscaler(min_containers=warm)
    return warm


# Daily ingest, early morning Pacific (before the dashboard warms up at 06:00).
INGEST_HOUR = 5
# Each run reaches back at least this far, and further when an account's last
# successful fetch is older, so a missed day backfills on the next run.
DAILY_LOOKBACK_DAYS = 7
# Once a week (Monday, 0 = Monday) a long run re-reads two months, in case
# Clipper corrected an older fare, and retries accounts waiting on a re-login.
WEEKLY_RUN_DAY = 0
WEEKLY_LOOKBACK_DAYS = 65
# How long a new rider's open dashboard has to show their rides before they're
# emailed about them: the page checks every few seconds during an import, and
# every minute after.
IMPORT_EMAIL_WAIT = 120
# Seconds between accounts' logins (jittered), so several accounts don't sign
# in to Clipper back to back.
LOGIN_SPACING_SECONDS = 20


@app.function(
    image=image,
    secrets=[clippertv_secret],
    # NOTE: when a staging environment is added later, gate this schedule so a
    # staging deploy does not double-ingest into the shared Turso DB.
    schedule=modal.Cron(f"0 {INGEST_HOUR} * * *", timezone="America/Los_Angeles"),
    # Keep the ingest in US regions. Unpinned, Modal placed a run in Amsterdam
    # (Azure), whose address got a 403 from Clipper's login page; 30 probes from
    # US regions and default placement all got 200. Narrows where it runs, so it
    # is not a guarantee. Broad-region pinning costs 1.15x on a ~1 min job.
    region="us",
    # Generous ceiling: accounts run serially, each 65-day pull is three CSV
    # requests with up to 3x60s retries, and Modal bills only actual runtime.
    timeout=3600,
)
def ingest(weekly: bool = False, only: str = "") -> dict[str, int]:
    """Fetch recent rides for every account.

    ``weekly`` forces the long run; ``only`` runs just the user whose sign-in
    email starts with it (``modal run modal_app.py::ingest --only kavwad``).
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from clippertv import logs
    from clippertv.scheduler.service import run_ingestion

    logs.configure("ingest")
    today = datetime.now(ZoneInfo("America/Los_Angeles"))
    asked = weekly or bool(only)
    weekly = weekly or today.weekday() == WEEKLY_RUN_DAY
    trigger = ("manual " if asked else "") + ("weekly" if weekly else "daily")
    healthcheck = os.environ.get("HEALTHCHECK_URL")
    # The run's own totals and each account's are on the ingest.run and
    # ingest.user events; this one says what the health check was told.
    with logs.event("ingest.cron", trigger=trigger) as ev:
        try:
            results = run_ingestion(
                days=WEEKLY_LOOKBACK_DAYS if weekly else DAILY_LOOKBACK_DAYS,
                retry_flagged=weekly,
                pause=LOGIN_SPACING_SECONDS,
                only=only or None,
                trigger=trigger,
            )
        except Exception as e:
            # Exception type only: its message can carry DB URLs or row data,
            # and the ping goes to a third-party service. The event has the
            # traceback.
            ev["healthcheck"] = _ping(
                healthcheck, "/fail", f"ingest crashed: {type(e).__name__}"
            )
            raise

        total_new = sum(r.new_rows for r in results)
        failures = [r for r in results if r.error]
        # A first-time Clipper hiccup retries tomorrow, so it doesn't fail the
        # health check; a second day in a row, or anything else, does.
        alarming = [r for r in failures if not r.transient]
        seen = sum(r.seen_rows for r in results)
        newest = max((w for r in results for w in r.newest.values()), default="none")
        head = (
            f"{trigger} ingest complete: {len(results)} account(s), "
            f"{seen} row(s) from Clipper, {total_new} new, newest ride {newest}; "
            f"{len(failures)} failure(s), {len(alarming)} not transient"
        )

        # The summary goes in the ping body so healthchecks.io keeps each
        # run's outcome after Modal's logs expire. It carries account errors
        # (our own messages about Clipper) but not account emails, since
        # healthchecks.io is a third-party service.
        # An operator or pass name never stored before: a new agency or fare
        # product to check (does it get a sensible name, mode and color?).
        # Agency and product names only, so it can go in the ping; it pings
        # /fail once so the alert email says so, and the next day's run
        # clears it.
        firsts = sorted({f for r in results for f in r.first_sightings})
        # Lyft Bike emails that no parser recognizes: most likely a receipt
        # whose layout changed. Their rides are missing until the parser
        # learns it (the emails are kept, so a rebuild then picks them up).
        # Pings /fail every day until then. Counts and dates only: no email
        # text leaves Modal.
        unread = _unreadable_lyft_emails()
        summary = "\n".join(
            [head]
            + [f"  FAILED: {r.error}" for r in failures]
            + (
                [f"  FIRST SEEN (check how it displays): {', '.join(firsts)}"]
                if firsts
                else []
            )
            + ([f"  LYFT EMAILS NOT RECOGNIZED: {unread}"] if unread else [])
        )
        alert = bool(alarming or firsts or unread)
        ev.update(
            accounts=len(results),
            new_rows=total_new,
            failures=len(failures),
            alarming=len(alarming),
            first_sightings=firsts,
            lyft_emails_unread=unread or None,
        )
        ev["healthcheck"] = _ping(healthcheck, "/fail" if alert else "", summary)
        if alert:
            ev.fail("ingest needs a look", summary=summary)

    # Outside the event above, so a limit we're near is a page of its own.
    from clippertv.data.db import get_database
    from clippertv.scheduler.growth import check_growth

    check_growth(get_database())

    return {
        "accounts": len(results),
        "new_rows": total_new,
        "failures": len(failures),
    }


@app.function(
    image=image,
    secrets=[clippertv_secret],
    # A new rider is watching, and most of the time goes to the database: each
    # rebuild along the way took about a minute from "us" (Dec 2026).
    region=DB_REGION,
    # ~17 three-month chunks (more for a busy rider), spaced ~2 s apart, plus
    # Clipper's own retries.
    timeout=1800,
    # One import at a time: users connecting together queue up rather than
    # signing in to Clipper side by side.
    max_containers=1,
)
def first_import(user_id: str) -> dict[str, int]:
    """Import a newly connected user's history, back to Clipper's start.

    Spawned by the dashboard (``clippertv.scheduler.first_import``) when a
    user connects Clipper. Their window reaches back to Jan 2023 because they
    have never been fetched; a user who has been is caught up from their last
    fetch.
    """
    from clippertv import logs
    from clippertv.scheduler.first_import import import_user

    # Its ingest.run and ingest.user events say how it went.
    logs.configure("first_import")
    results = import_user(user_id, DAILY_LOOKBACK_DAYS)
    import_email.spawn(user_id)
    return {
        "new_rows": sum(r.new_rows for r in results),
        "failures": sum(1 for r in results if r.error),
    }


@app.function(
    image=image,
    secrets=[clippertv_secret],
    region=DB_REGION,
    # As often as the shortest wait (scheduler/first_import.py, FIRST_GAP).
    # Nearly always one query and nothing to do.
    schedule=modal.Cron("*/15 * * * *"),
)
def retry_empty_imports() -> int:
    """Ask Clipper again for new riders whose whole history came back empty."""
    from datetime import UTC, datetime

    from clippertv import logs
    from clippertv.data.user_store import UserStore
    from clippertv.scheduler.first_import import retry_empty_histories

    logs.configure("retry_empty_imports")
    with logs.event("import.retry") as ev:
        now = datetime.now(UTC).replace(tzinfo=None)
        started = retry_empty_histories(UserStore.from_env(), now)
        ev["started_user_ids"] = started
    return len(started)


@app.function(
    image=image,
    secrets=[clippertv_secret],
    timeout=900,
    # A rebuild rewrites every derived row: next to the database it takes a
    # fraction of the time, so an upload shows up on the dashboard sooner.
    region=DB_REGION,
    # Uploads queue their rebuilds rather than running several side by side,
    # and one that collides with the daily ingest's rebuild tries again.
    max_containers=1,
    retries=modal.Retries(max_retries=2, initial_delay=30.0),
)
def rebuild() -> int:
    """Rebuild the derived tables: by hand, or after a bank-card upload.

    The ingest rebuilds after each run itself. Settings spawns this after a
    rider uploads a bank-card trip history (``clippertv.derive.background``).
    """
    from clippertv import logs
    from clippertv.data.db import get_database
    from clippertv.derive.rebuild import rebuild as run_rebuild

    logs.configure("rebuild")  # the rebuild emits its own event
    built = run_rebuild(get_database())
    return len(built.boardings)


@app.function(
    image=image,
    secrets=[clippertv_secret, backup_secret],
    # An hour after the ingest starts, which is as long as it can run, so each
    # backup has that morning's rides.
    schedule=modal.Cron(f"0 {INGEST_HOUR + 1} * * *", timezone="America/Los_Angeles"),
    region=DB_REGION,
    timeout=900,
)
def backup() -> str:
    """Copy the whole database to R2, encrypted (``clippertv.data.backup``)."""
    from clippertv import logs
    from clippertv.data.backup import Bucket, run_backup
    from clippertv.data.turso_client import connect

    logs.configure("backup")  # the backup emits its own event
    try:
        return run_backup(connect, Bucket.from_env(), os.environ["ENCRYPTION_KEY"])
    except Exception as e:
        # The ingest's health check: tomorrow's ingest clears it. Exception
        # type only, as there.
        _ping(
            os.environ.get("HEALTHCHECK_URL"),
            "/fail",
            f"backup failed: {type(e).__name__}",
        )
        raise


@app.function(
    image=image,
    secrets=[clippertv_secret],
    # After the ingest, and an hour later for whatever didn't go or wasn't in.
    schedule=modal.Cron("0 8,9 * * *", timezone="America/Los_Angeles"),
    region=DB_REGION,
    timeout=900,
    max_containers=1,
)
def emails(only: str = "", samples: bool = False) -> dict[str, int]:
    """Send riders the emails they're due (``clippertv.mail``).

    ``modal run modal_app.py::emails --only kavwad`` sends one user theirs;
    with ``--samples``, one of each kind.
    """
    from clippertv import logs
    from clippertv.mail.run import run

    logs.configure("emails")  # the run emits its own event
    return dict(run(only=only, samples=samples).sent)


@app.function(image=image, secrets=[clippertv_secret], region=DB_REGION, timeout=300)
def import_email(user_id: str) -> int:
    """Tell a new rider their first import is done, unless they're watching."""
    import time

    from clippertv import logs
    from clippertv.mail.run import import_is_news, tell_import_done

    logs.configure("emails")
    if not import_is_news(user_id):
        return 0
    # An open dashboard says so within seconds.
    time.sleep(IMPORT_EMAIL_WAIT)
    return sum(tell_import_done(user_id).sent.values())


def _unreadable_lyft_emails() -> str:
    """'N, newest <date>' for Lyft Bike emails no parser reads, or ''."""
    from clippertv.data.db import get_database
    from clippertv.ingest.lyft_bike import unreadable_emails

    try:
        unread = unreadable_emails(get_database())
    except Exception as e:
        return f"check failed: {type(e).__name__}"
    return f"{len(unread)}, newest {unread[-1][1][:10]}" if unread else ""


def _ping(base_url: str | None, suffix: str, body: str) -> dict[str, str]:
    """Best-effort healthchecks.io ping; never raises. Says how it went."""
    kind = suffix.lstrip("/") or "success"
    if not base_url:
        return {"ping": kind, "sent": "no HEALTHCHECK_URL"}
    import requests

    try:
        resp = requests.post(f"{base_url}{suffix}", data=body.encode(), timeout=10)
        resp.raise_for_status()
    except Exception as e:
        # The type only: the message would carry the URL, which is the secret.
        return {"ping": kind, "sent": "failed", "error": type(e).__name__}
    return {"ping": kind, "sent": "ok"}
