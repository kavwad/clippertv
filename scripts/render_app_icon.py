"""Render scripts/app-icon.html to the home screen icons (PNG).

Writes apple-touch-icon.png (180, iOS "Add to Home Screen"), icon-192.png and
icon-512.png (web app manifest) into src/clippertv/web/static/.

Needs Playwright with Chromium: ``uv run --with playwright python
scripts/render_app_icon.py`` (run ``playwright install chromium`` once).
"""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "scripts" / "app-icon.html"
STATIC = ROOT / "src" / "clippertv" / "web" / "static"
SIZES = {"apple-touch-icon.png": 180, "icon-192.png": 192, "icon-512.png": 512}


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, size in SIZES.items():
            # The page is laid out at 512 CSS px and scaled down to `size`.
            page = browser.new_page(
                viewport={"width": 512, "height": 512},
                device_scale_factor=size / 512,
            )
            page.goto(SOURCE.as_uri())
            page.screenshot(path=str(STATIC / name), type="png")
            page.close()
            print(f"Wrote {(STATIC / name).relative_to(ROOT)}")
        browser.close()


if __name__ == "__main__":
    main()
