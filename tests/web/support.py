"""What the web tests share besides fixtures (those are in conftest.py)."""

from clippertv.data.db import Database
from clippertv.derive.rebuild import rebuild


class CountingDatabase(Database):
    """A Database that counts its statements (each is a round trip to Turso)."""

    def __init__(self, conn) -> None:
        super().__init__(lambda: conn)
        self.count = 0

    def execute(self, sql, params=()):
        self.count += 1
        return super().execute(sql, params)


def add_ride(conn, trip_id: str, when: str, fare: float = 3.0) -> None:
    """Store a Muni ride on card 900 and rebuild the derived tables."""
    conn.execute(
        "INSERT INTO raw_csv (trip_id, account_number, start_datetime,"
        " start_location, fare, operator, last_seen)"
        " VALUES (?, '900', ?, 'Castro', ?, 'Muni', '2026-12-19 10:00:00')",
        [trip_id, when, fare],
    )
    conn.commit()
    rebuild(Database(lambda: conn))
