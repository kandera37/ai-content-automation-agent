"""Explicit local configuration; no ancestor .env discovery and no network by default."""

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent


def load_local_env():
    load_dotenv(ROOT / ".env", override=False)


load_local_env()
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "UTC")
DATABASE_PATH = Path(
    os.getenv("DATABASE_PATH", str(ROOT / ".runtime" / "agent.sqlite3"))
).resolve()


def require_network():
    if (
        os.getenv("APP_MODE", "demo") != "connected"
        or os.getenv("ALLOW_NETWORK", "0") != "1"
    ):
        raise RuntimeError(
            "Network is disabled. Configure APP_MODE=connected and ALLOW_NETWORK=1 explicitly."
        )


def telegram_sources():
    return [
        s.strip() for s in os.getenv("TELEGRAM_SOURCES", "").split(",") if s.strip()
    ]
