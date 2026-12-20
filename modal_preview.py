"""The read-only preview of ClipperTV: any branch's dashboard on the real data.

A separate Modal app (``clippertv-preview``) with only the dashboard: no daily
ingest, no first imports, no rebuilds, no warm container. Its secret,
``clippertv-preview``, carries a read-only Turso token, so it can show every
page but can't change anyone's rides, and an ENCRYPTION_KEY of its own, so it
can't read stored Clipper passwords. ``CLIPPERTV_PREVIEW=1`` puts a banner on
every page and keeps it from spawning production's functions
(``clippertv.jobs``).

Deploy a branch: the "Preview" workflow in GitHub Actions (Run workflow, pick
the branch), or ``uv run modal deploy modal_preview.py`` from a checkout.
Served at https://preview.clippertv.app through the Cloudflare Worker, behind
its own Access application. One preview at a time: the last deploy wins.
A branch that adds a migration can't run here until the migration is on prod.
"""

import os
import subprocess

import modal

app = modal.App("clippertv-preview")


def _commit() -> str:
    """The commit being deployed, so every log line can name it.

    CI sets GITHUB_SHA; a deploy from a checkout asks git. Inside a container
    the image's own GIT_COMMIT answers, so the image is defined the same way.
    """
    sha = os.environ.get("GITHUB_SHA") or os.environ.get("GIT_COMMIT")
    if sha or not modal.is_local():
        return sha or ""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return out.stdout.strip()


image = (
    modal.Image.debian_slim(python_version="3.13")
    .uv_sync()
    .env({"PYTHONPATH": "/root/src", "CLIPPERTV_PREVIEW": "1", "GIT_COMMIT": _commit()})
    .add_local_dir("src", "/root/src")
)

# Next to the database, like production's dashboard (see modal_app.py).
DB_REGION = "us-west"


@app.function(
    image=image,
    secrets=[modal.Secret.from_name("clippertv-preview")],
    region=DB_REGION,
    # Scales to zero when idle: a first visit waits for a cold start.
    scaledown_window=300,
    # Requests enter Modal in Oregon too; fixed at the first deploy.
    routing_region=DB_REGION,
)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def dashboard():
    from clippertv.web.main import app as fastapi_app

    return fastapi_app
