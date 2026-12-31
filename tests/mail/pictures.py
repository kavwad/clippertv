"""Pictures of every email, for a made-up rider.

    uv run --with playwright python -m tests.mail.pictures [--width 1000]

They go to ``tmp/emails/``. Set ``CHROMIUM`` to use a browser Playwright didn't
install itself.
"""

from __future__ import annotations

import argparse
import logging
import os
from datetime import date, timedelta
from pathlib import Path

from clippertv.web.templating import STATIC_DIR
from tests.mail.replay import Replay, utc
from tests.scenarios import World, _regular

OUT = Path("tmp/emails")
JAN_3 = date(2027, 1, 3)


def _months(w: World):
    """Someone who won December, on top of a new system."""
    user = _regular(w, since=date(2025, 1, 4))
    w.conn.execute("UPDATE users SET import_done_at = NULL, news_from = '2026-06-01'")
    maya, theo = w.rider("Maya"), w.rider("Theo")
    w.rides(maya, date(2025, 1, 1), date(2026, 12, 30), 4)
    w.rides(theo, date(2025, 1, 1), date(2026, 12, 30), 7)
    w.rides(
        user, date(2026, 12, 2), date(2026, 12, 30), 2, op="AC Transit", start="51B"
    )
    w.ride(user, date(2026, 12, 12), "SamTrans", "292")
    w.bike(user, date(2026, 12, 3), date(2026, 12, 9))
    w.race(user, maya, theo)
    return user


def emails() -> dict[str, str]:
    """name -> HTML."""
    w = World(JAN_3)
    user = _months(w)
    waiting, bank = w.rider("Ana"), w.store.create_user("bank@example.com")
    w.conn.execute("UPDATE users SET import_done_at = NULL")
    w.rides(waiting, date(2026, 1, 1), date(2026, 12, 20), 3)
    w.bank(waiting, date(2026, 12, 10), date(2026, 12, 2))
    days = [date(2026, 6, 1) + timedelta(days=n) for n in range(0, 200, 4)]
    w.bank(bank, date(2026, 12, 20), *days)
    new, empty, bare = w.rider("Newt"), w.rider("Emma"), w.rider("Bea")
    w.store.sync_listed_cards(bare.id, [])
    w.rides(new, date(2025, 1, 1), date(2026, 12, 20), 3)
    locked = _regular(w, "Lou")
    w.store.mark_import_seen(locked.id, utc(JAN_3, 5))
    w.store.set_needs_reauth(locked.id, True)
    r = Replay(w)
    max_ = w.rider("Max")
    w.rides(max_, date(2026, 11, 1), date(2026, 12, 30), 2)
    w.store.mark_import_seen(max_.id, utc(JAN_3, 5))
    w.race(new, waiting, user)
    w.store.join_race(max_, new)
    r.rebuild(utc(JAN_3, 6))
    r.ask(w.rider("Zoë", imported=False), locked, utc(JAN_3, 7))
    r.emails(utc(JAN_3, 8))
    r.emails(utc(JAN_3 + timedelta(days=1), 8))
    who = {
        "month-recap": user,
        "month-waiting": waiting,
        "upload": bank,
        "import-done": new,
        "import-empty": empty,
        "import-no-card": bare,
    }
    found = {name: r.to(rider)[0].message.html for name, rider in who.items()}
    found["joined"] = r.to(new)[1].message.html
    found["password"], found["race"] = (m.message.html for m in r.to(locked)[:2])

    w = World(date(2026, 12, 3))
    user = _regular(w, since=date(2025, 1, 4))
    w.conn.execute("UPDATE users SET import_done_at = NULL, news_from = '2026-06-01'")
    w.rides(user, date(2026, 11, 1), date(2026, 11, 30), 1, start="N", at="19:00")
    r = Replay(w)
    r.emails(utc(date(2026, 12, 3), 8))
    found["month-record"] = r.to(user)[0].message.html
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description="Draw every email.")
    parser.add_argument("--width", type=int, default=390)
    width = parser.parse_args().width
    logging.disable()
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM"))
        page = browser.new_page(
            viewport={"width": width, "height": 300}, device_scale_factor=2
        )
        page.route(
            "**/static/*",
            lambda route: route.fulfill(
                path=STATIC_DIR / route.request.url.rsplit("/", 1)[1]
            ),
        )
        for name, html in emails().items():
            page.set_content(html)
            spills = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            page.screenshot(path=OUT / f"{name}-{width}.png", full_page=True)
            print(name, "RUNS OFF THE EDGE" if spills else "")
        browser.close()
    print(f"Wrote {OUT}/")


if __name__ == "__main__":
    main()
