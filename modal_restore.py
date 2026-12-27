"""Fetch a database backup from R2 and decrypt it, as a plain SQLite file.

    uv run modal run modal_restore.py --list
    uv run modal run modal_restore.py                      # the newest
    uv run modal run modal_restore.py --date 2026-12-19    # that (UTC) day's last

Writes to ./backups (ignored by git). It holds every rider's data in the
clear: delete it when done. It runs on Modal because the bucket's credentials
and ENCRYPTION_KEY are there. To load the file into a new Turso database:
``clippertv-restore`` (``clippertv.data.backup``), and see CLAUDE.md.
"""

import modal
from modal_app import backup_secret, clippertv_secret
from modal_app import image as app_image

app = modal.App("clippertv-restore")

# As in modal_migrate.py: importing this file in the container imports
# modal_app too.
image = app_image.add_local_python_source("modal_app")


@app.function(image=image, secrets=[clippertv_secret, backup_secret], timeout=300)
def fetch(date: str = "") -> tuple[str, bytes, list[str]]:
    """A backup's key, its SQLite file, and the users gone since it was made."""
    import os

    from clippertv.data.backup import Bucket, gone_since, pick, unseal

    bucket = Bucket.from_env()
    encryption_key = os.environ["ENCRYPTION_KEY"]
    keys = bucket.keys()
    key = pick(keys, date or None)
    database = unseal(bucket.get(key), encryption_key)
    newest = unseal(bucket.get(keys[-1]), encryption_key)
    return key, database, gone_since(database, newest)


@app.function(image=image, secrets=[backup_secret], timeout=300)
def keys() -> list[str]:
    from clippertv.data.backup import Bucket

    return Bucket.from_env().keys()


@app.local_entrypoint()
def main(date: str = "", list: bool = False) -> None:
    import os
    from pathlib import Path

    if list:
        print("\n".join(keys.remote()) or "no backups")
        return
    key, database, gone = fetch.remote(date)
    path = Path("backups") / Path(key).name.removesuffix(".gz.enc")
    path.parent.mkdir(exist_ok=True)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb"
    ) as f:
        f.write(database)
    print(f"wrote {path} (riders' data in the clear: delete it when done)")
    if gone:
        print(
            f"{len(gone)} user(s) in it aren't in the newest backup. If they"
            " deleted their account, delete them again after restoring:"
        )
        print("\n".join(f"  {user_id}" for user_id in gone))
