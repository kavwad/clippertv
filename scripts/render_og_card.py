"""Render scripts/og-card.html to the link preview image (1200x630 JPEG).

Needs Playwright with Chromium: ``uv run --with playwright python
scripts/render_og_card.py`` (run ``playwright install chromium`` once).
"""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "scripts" / "og-card.html"
TARGET = ROOT / "src" / "clippertv" / "web" / "static" / "og-card.jpg"


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 630})
        page.goto(SOURCE.as_uri())
        page.evaluate("document.fonts.ready")
        page.screenshot(path=str(TARGET), type="jpeg", quality=88)
        browser.close()
    print(f"Wrote {TARGET.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
