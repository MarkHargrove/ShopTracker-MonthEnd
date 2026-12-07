"""Make ShopTracker's shared modules importable.

ShopTracker is a git submodule at ./shoptracker, pinned to the commit this app was
tested against. Its Qt-free modules (database, export_writer, cc_matcher) are imported
from there and never copied, so the desktop app and this one share one schema.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOPTRACKER_DIR = ROOT / "shoptracker"

if not (SHOPTRACKER_DIR / "database.py").exists():
    raise ImportError(
        f"ShopTracker submodule missing at {SHOPTRACKER_DIR}; "
        "run `git submodule update --init`")
if str(SHOPTRACKER_DIR) not in sys.path:
    sys.path.insert(0, str(SHOPTRACKER_DIR))

from . import config  # noqa: E402,F401  (loads .env before DB access)
import database  # noqa: E402,F401
