"""Settings read from the environment (.env in the repo root, loaded once)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DEFAULT_PARSE_MODEL = "claude-opus-5-5"


def data_dir() -> Path:
    return Path(os.environ.get("MONTHEND_DATA_DIR") or ROOT / "data")


def parse_model() -> str:
    return os.environ.get("MONTHEND_PARSE_MODEL") or DEFAULT_PARSE_MODEL


def accounts() -> list[str]:
    raw = os.environ.get("MONTHEND_ACCOUNTS", "")
    return [a.strip() for a in raw.split(",") if a.strip()]


def password_hash() -> str:
    return os.environ.get("MONTHEND_PASSWORD_HASH", "")


def secret_key() -> str:
    return os.environ.get("MONTHEND_SECRET_KEY", "")
