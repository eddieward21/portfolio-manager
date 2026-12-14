"""Dispatch the LaunchAgent's clock ticks using New York time."""

import os
from datetime import datetime
from pathlib import Path
from subprocess import run
import sys
from zoneinfo import ZoneInfo


def main():
    now = datetime.now(ZoneInfo("America/New_York"))
    if now.hour == 0 and now.minute <= 15:
        arguments = ["sync_plaid_daily", "--overnight"]
    elif now.hour >= 13:
        arguments = ["snapshot_plaid_close"]
    else:
        return 0

    project = Path(__file__).resolve().parents[2]
    environment = {**os.environ, "PYTHONUNBUFFERED": "1"}
    return run(
        [sys.executable, "-B", "manage.py", *arguments],
        cwd=project, env=environment,
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
