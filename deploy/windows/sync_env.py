"""Merge deployment variables into the persistent Windows .env before Django starts."""
import ctypes
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values, set_key


def sync(path, values):
    missing = [k for k, v in values.items() if not isinstance(v, str) or not v.strip()]
    if missing or len(values) != 21:
        raise ValueError("Expected 21 repository variables. Missing: " + ", ".join(missing))
    old = dotenv_values(path, encoding="utf-8-sig", interpolate=False) if path.exists() else {}
    if old.get("PLAID_TOKEN_KEY") and old["PLAID_TOKEN_KEY"] != values["PLAID_TOKEN_KEY"]:
        raise ValueError("PLAID_TOKEN_KEY differs. Migrate encrypted tokens before rotating it.")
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
    sync(Path(sys.argv[1]), json.loads(sys.stdin.buffer.read()))
