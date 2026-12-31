"""Configuration management for ClipperTV."""

import hashlib
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from pydantic import BaseModel

# EnvConfig reads the environment when this module is imported, so a local
# .env has to be loaded first. Real environment variables win over the file.
load_dotenv()

# Clipper's ride times are Bay Area local time, and so is "today".
LOCAL_TZ = ZoneInfo("America/Los_Angeles")


def _hash_color(name: str) -> str:
    """Generate a deterministic, visually distinct color from a string."""
    h = int(hashlib.sha256(name.encode()).hexdigest()[:8], 16)
    hue = h % 360
    saturation = 45 + (h >> 12) % 25  # 45-69%
    lightness = 35 + (h >> 20) % 20  # 35-54%
    return _hsl_to_hex(hue, saturation, lightness)


def _hsl_to_hex(h: int, saturation: int, lightness: int) -> str:
    """Convert HSL (0-360, 0-100, 0-100) to hex color string."""
    s_f, l_f = saturation / 100, lightness / 100
    c = (1 - abs(2 * l_f - 1)) * s_f
    x = c * (1 - abs((h / 60) % 2 - 1))
    m = l_f - c / 2
    if h < 60:
        r, g, b = c, x, 0
    elif h < 120:
        r, g, b = x, c, 0
    elif h < 180:
        r, g, b = 0, c, x
    elif h < 240:
        r, g, b = 0, x, c
    elif h < 300:
        r, g, b = x, 0, c
    else:
        r, g, b = c, 0, x
    return f"#{int((r + m) * 255):02X}{int((g + m) * 255):02X}{int((b + m) * 255):02X}"


class TransitCategories(BaseModel):
    """Transit category display configuration."""

    color_map: dict[str, str] = {
        "Muni Bus": "#DF5134",
        "Muni Metro": "#F6AF30",
        "Muni Streetcar": "#C8A2C8",
        "BART": "#258BB4",
        "Cable Car": "#8B4513",
        "Caltrain": "#165755",
        "SF Bay Ferry": "#67C7C2",
        "Golden Gate Ferry": "#B5473A",
        "Treasure Island Ferry": "#7A8FA6",
        "AC Transit": "#59934F",
        "SamTrans": "#B48AA8",
        "VTA": "#29588C",
        "Golden Gate Transit": "#E58041",
        # Agencies no rider here has used yet, so the charts don't fall back
        # to a hashed color the day someone does. Settings only offers the
        # ones a rider has actually ridden.
        "Marin Transit": "#3E7CB1",
        "County Connection": "#2F6DB5",
        "Tri Delta Transit": "#C8102E",
        "WestCAT": "#00838F",
        "SolTrans": "#6A9E3F",
        "FAST": "#7B5EA7",
        "VINE": "#8E3B5B",
        "SMART": "#6CA044",
        "Santa Rosa CityBus": "#D4A017",
        "Sonoma County Transit": "#4F8A8B",
        "Petaluma Transit": "#B5651D",
        "Union City Transit": "#5A6FA8",
        "Vacaville City Coach": "#A0522D",
        "Wheels": "#2E8B57",
        "Dumbarton Express": "#4B6584",
        "Lyft Bike": "#9B4F8C",  # plum: Lyft's neon pink clashed with Muni's red
        "Unknown": "#888888",
        "Other": "#888888",
    }

    def get_color(self, category: str) -> str:
        """Get color for a category, hashing unknown names as fallback."""
        return self.color_map.get(category, _hash_color(category))


class AppConfig(BaseModel):
    """Main application configuration."""

    transit_categories: TransitCategories = TransitCategories()


config = AppConfig()


class EnvConfig:
    """Environment-based configuration for authentication and database."""

    # Database
    TURSO_DATABASE_URL: str | None = os.getenv("TURSO_DATABASE_URL")
    TURSO_AUTH_TOKEN: str | None = os.getenv("TURSO_AUTH_TOKEN")

    # Authentication
    # Cloudflare Access (sign-in). Team domain like "myteam.cloudflareaccess.com";
    # audience is the Access application's AUD tag.
    CF_ACCESS_TEAM_DOMAIN: str | None = os.getenv("CF_ACCESS_TEAM_DOMAIN")
    CF_ACCESS_AUD: str | None = os.getenv("CF_ACCESS_AUD")
    # Local development only: treat every request as this email when Cloudflare
    # Access is not configured. Ignored whenever CF_ACCESS_* is set.
    DEV_AUTH_EMAIL: str | None = os.getenv("DEV_AUTH_EMAIL")

    # Encryption
    ENCRYPTION_KEY: str | None = os.getenv("ENCRYPTION_KEY")

    # App
    APP_URL: str = os.getenv("APP_URL", "http://localhost:8000")
    # The read-only preview (modal_app.py, deployed with CLIPPERTV_PREVIEW=1):
    # starts no background jobs and says so on every page.
    PREVIEW: bool = os.getenv("CLIPPERTV_PREVIEW") == "1"

    # Forwarded receipts: riders forward to <token>@TAP_DOMAIN; the Cloudflare
    # Email Worker posts each message to /inbound/email. With INBOUND_SECRET set,
    # only a request carrying it (the Worker's) is accepted.
    TAP_DOMAIN: str = os.getenv("TAP_DOMAIN", "clippertv.app")
    INBOUND_SECRET: str | None = os.getenv("INBOUND_SECRET")
