"""Merge deployment variables into the persistent Windows .env before Django starts."""
import ctypes
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values, set_key


REQUIRED = set("""
DB_ENGINE DB_HOST DB_PORT DB_NAME DB_USER DB_PASSWORD FRED_API_KEY GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET
IBKR_ACCOUNT IBKR_ALLOW_NON_PAPER_PORT IBKR_CLIENT_ID IBKR_HOST IBKR_PORT IBKR_READONLY
PLAID_CLIENT_ID PLAID_CLIENT_NAME PLAID_ENV PLAID_SECRET PLAID_TOKEN_FILE PLAID_TOKEN_KEY PLAID_USER_ID
SCHWAB_ACCOUNT_HASH SCHWAB_CLIENT_ID SCHWAB_CLIENT_SECRET SCHWAB_REDIRECT_URI SCHWAB_TOKEN_FILE
""".split())


def sync(path, values, backup=None):
    missing = [k for k, v in values.items() if not isinstance(v, str) or not v.strip()]
    missing.extend(sorted(REQUIRED - values.keys()))
    if missing:
        raise ValueError("Missing deployment settings: " + ", ".join(missing))
    if values["DB_ENGINE"] not in ("postgresql", "sqlite", "sqlite3"):
        raise ValueError("Invalid DB_ENGINE")
    old = dotenv_values(path, encoding="utf-8-sig", interpolate=False) if path.exists() else {}
    if old.get("PLAID_TOKEN_KEY") and old["PLAID_TOKEN_KEY"] != values["PLAID_TOKEN_KEY"]:
        raise ValueError("PLAID_TOKEN_KEY differs. Migrate encrypted tokens before rotating it.")
    if values["DB_ENGINE"] == "postgresql" and backup:
        from pg_database import postgres
        postgres(values, backup)
    if values.items() <= old.items():
        return

    with TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / ".env"
        if path.exists():
            staged.write_text(path.read_text(encoding="utf-8-sig"), encoding="utf-8")
        for key, value in values.items():
            set_key(staged, key, value)
        if dotenv_values(staged) != {**dotenv_values(path), **values}:
            raise ValueError("Could not verify the staged .env")
        if os.name == "nt" and path.exists():
            # Preserve the existing file's Windows permissions.
            if not ctypes.windll.kernel32.ReplaceFileW(str(path), str(staged), None, 0, None, None):
                raise ctypes.WinError()
        else:
            os.replace(staged, path)


if __name__ == "__main__":
    sync(Path(sys.argv[1]), json.loads(sys.stdin.buffer.read()), Path(sys.argv[2]))
