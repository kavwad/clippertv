"""Render the link preview images (1200x630 JPEG) from scripts/og-*.html.

og-card is the site's; og-race is for riders' race links.

Needs Playwright with Chromium: ``uv run --with playwright python
scripts/render_og_card.py`` (run ``playwright install chromium`` once).
"""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "clippertv" / "web" / "static"
NAMES = ("og-card", "og-race")


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 630})
        for name in NAMES:
            target = STATIC / f"{name}.jpg"
            page.goto((ROOT / "scripts" / f"{name}.html").as_uri())
            page.evaluate("document.fonts.ready")
            page.screenshot(path=str(target), type="jpeg", quality=88)
            print(f"Wrote {target.relative_to(ROOT)}")
        browser.close()


if __name__ == "__main__":
    main()
