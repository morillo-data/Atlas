"""
atlas.config — environment-driven configuration.

Reads from environment variables and a .env file if present. Exposes
typed getters for the rest of the codebase. Never reads from anywhere
else.
"""

from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()  # No-op in production if .env doesn't exist


# ============================================================
# Backend
# ============================================================

def backend() -> str:
    """Active data backend. Today: 'sheets' only."""
    return os.environ.get("ATLAS_BACKEND", "sheets").lower()


# ============================================================
# Google Sheets
# ============================================================

@lru_cache(maxsize=1)
def sheets_file_id() -> str:
    """ID of the master workbook. Required."""
    v = os.environ.get("SHEETS_FILE_ID")
    if not v:
        raise ConfigError("SHEETS_FILE_ID is required but not set")
    return v


# ============================================================
# Telegram
# ============================================================

@lru_cache(maxsize=1)
def telegram_bot_token() -> str:
    v = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not v:
        raise ConfigError("TELEGRAM_BOT_TOKEN is required but not set")
    return v


@lru_cache(maxsize=1)
def telegram_authorized_users() -> set[int]:
    """Set of authorized Telegram user IDs. Senders not in this set are ignored."""
    raw = os.environ.get("TELEGRAM_AUTHORIZED_USERS", "")
    if not raw.strip():
        raise ConfigError(
            "TELEGRAM_AUTHORIZED_USERS is required and must be a comma-separated list"
        )
    return {int(x.strip()) for x in raw.split(",") if x.strip()}


# ============================================================
# Anthropic API
# ============================================================

@lru_cache(maxsize=1)
def anthropic_api_key() -> str:
    v = os.environ.get("ANTHROPIC_API_KEY")
    if not v:
        raise ConfigError("ANTHROPIC_API_KEY is required but not set")
    return v


def anthropic_model() -> str:
    """Model used for Vision parsing. Default is sonnet for price/perf balance."""
    return os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6-20250514")


# ============================================================
# Runtime
# ============================================================

def log_level() -> str:
    return os.environ.get("LOG_LEVEL", "INFO").upper()


def schema_version() -> str:
    """Schema version the app expects. Compared against 10_METADATA at startup."""
    return os.environ.get("SCHEMA_VERSION", "2.1.0")


def webhook_url() -> str | None:
    """If set, the bot runs in webhook mode. If unset, polling mode."""
    return os.environ.get("WEBHOOK_URL")


# ============================================================
# Exceptions
# ============================================================

class ConfigError(Exception):
    """Raised when a required configuration value is missing or invalid."""
    pass
