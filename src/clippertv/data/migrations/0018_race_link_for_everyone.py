"""Give every rider without a race link one, named for their first name.

"Sam Lee" gets sam, or sam2 if that's taken; a rider with no name gets rider,
rider2... New riders get theirs when their account is created
(``UserStore.create_user``); this is a frozen copy of the same naming.
"""

import re
import unicodedata


def _base(name: str | None) -> str:
    first = (name or "").split()[:1]
    plain = unicodedata.normalize("NFKD", "".join(first))
    ascii_name = plain.encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’]", "", ascii_name))
    return base[:26].strip("-") or "rider"


def up(conn) -> None:
    """Fill users.handle where it's empty, oldest account first."""
    taken = {
        row[0]
        for row in conn.execute(
            "SELECT handle FROM users WHERE handle IS NOT NULL"
        ).fetchall()
    }
    rows = conn.execute(
        "SELECT id, name FROM users WHERE handle IS NULL ORDER BY created_at, id"
    ).fetchall()
    for user_id, name in rows:
        base = handle = _base(name)
        number = 1
        while handle in taken:
            number += 1
            handle = f"{base}{number}"
        taken.add(handle)
        conn.execute("UPDATE users SET handle = ? WHERE id = ?", (handle, user_id))
