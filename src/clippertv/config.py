"""Configuration management for ClipperTV."""

import hashlib
import os

from pydantic import BaseModel


def _hash_color(name: str) -> str:
    """Generate a deterministic, visually distinct color from a string."""
    h = int(hashlib.sha256(name.encode()).hexdigest()[:8], 16)
    hue = h % 360
    saturation = 45 + (h >> 12) % 25  # 45-69%
    lightness = 35 + (h >> 20) % 20  # 35-54%
    return _hsl_to_hex(hue, saturation, lightness)


def _hsl_to_hex(h: int, s: int, l: int) -> str:  # noqa: E741
    """Convert HSL (0-360, 0-100, 0-100) to hex color string."""
    s_f, l_f = s / 100, l / 100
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
        "BART": "#258BB4",
        "Cable Car": "#8B4513",
        "Caltrain": "#165755",
        "Ferry": "#67C7C2",
        "AC Transit": "#59934F",
        "SamTrans": "#B48AA8",
        "VTA": "#29588C",
        "Golden Gate Transit": "#E58041",
        "Unknown": "#888888",
        "Other": "#888888",
    }

    def get_color(self, category: str) -> str:
        """Get color for a category, hashing unknown names as fallback."""
        return self.color_map.get(category, _hash_color(category))


class AppConfig(BaseModel):
    """Main application configuration."""

    app_title: str = "ClipperTV"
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

    # Email (for Phase 1.5)
    EMAIL_PROVIDER: str = os.getenv("EMAIL_PROVIDER", "resend")
    EMAIL_API_KEY: str | None = os.getenv("EMAIL_API_KEY")
    EMAIL_FROM: str = os.getenv("EMAIL_FROM", "ClipperTV <reports@clippertv.app>")

    # App
    APP_URL: str = os.getenv("APP_URL", "http://localhost:8501")

    @classmethod
    def validate(cls) -> None:
        """
        Validate required configuration.

        Raises:
            ValueError: If required environment variables are missing
        """
        required = [
            ("TURSO_DATABASE_URL", cls.TURSO_DATABASE_URL),
            ("TURSO_AUTH_TOKEN", cls.TURSO_AUTH_TOKEN),
        ]

        missing = [name for name, value in required if not value]
        if missing:
            raise ValueError(f"Missing required config: {', '.join(missing)}")

    @classmethod
    def validate_auth(cls) -> None:
        """
        Validate authentication configuration.

        Raises:
            ValueError: If authentication variables are missing
        """
        required = [
            ("ENCRYPTION_KEY", cls.ENCRYPTION_KEY),
        ]

        missing = [name for name, value in required if not value]
        if missing:
            raise ValueError(
                f"Missing required auth config: {', '.join(missing)}\n"
                "Generate a key with:\n"
                "  ENCRYPTION_KEY: python -c"
                ' "from cryptography.fernet import Fernet;'
                ' print(Fernet.generate_key().decode())"'
            )


env_config = EnvConfig()
