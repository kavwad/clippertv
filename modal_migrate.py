"""Apply pending schema migrations to the production database on Modal.

Deploy runs this before ``modal deploy modal_app.py``, so new code never meets
an old schema. It is its own tiny app: ``modal run`` on it starts nothing else.

    uv run modal run modal_migrate.py
"""

import modal
from modal_app import clippertv_secret, image

app = modal.App("clippertv-migrate")


@app.function(image=image, secrets=[clippertv_secret], timeout=300)
def migrate() -> list[str]:
    from clippertv.data.migrate import migrate as run_migrations
    from clippertv.data.turso_client import get_turso_client

    return [m.name for m in run_migrations(get_turso_client())]


@app.local_entrypoint()
def main() -> None:
    applied = migrate.remote()
    print("applied:", ", ".join(applied) if applied else "nothing, schema up to date")
