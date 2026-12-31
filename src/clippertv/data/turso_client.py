"""Opens connections to the Turso database."""

from typing import Any

try:
    import libsql
except ImportError:
    libsql = None


def connect() -> Any:
    """Open a new connection to the configured Turso database."""
    if libsql is None:
        raise ImportError("libsql is not installed. Install it with: uv add libsql")

    from clippertv.config import EnvConfig

    db_url = EnvConfig.TURSO_DATABASE_URL
    auth_token = EnvConfig.TURSO_AUTH_TOKEN

    if not db_url:
        raise ValueError(
            "TURSO_DATABASE_URL not set. "
            "Set it via the TURSO_DATABASE_URL environment variable."
        )

    if not auth_token:
        raise ValueError(
            "TURSO_AUTH_TOKEN not set. "
            "Set it via the TURSO_AUTH_TOKEN environment variable."
        )

    # Connect directly to remote (simpler, no cache issues)
    # libsql is a compiled module that ships no types.
    return libsql.connect(db_url, auth_token=auth_token)  # ty: ignore[missing-attribute] no types
