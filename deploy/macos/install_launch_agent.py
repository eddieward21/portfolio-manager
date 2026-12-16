"""Install the project LaunchAgent for the current macOS user."""

import os
import plistlib
from pathlib import Path
from subprocess import run
import sys


def main():
    directory = Path(__file__).resolve().parent
    config = plistlib.loads((directory / "com.eddie.portfolio-midnight.plist").read_bytes())
    config["ProgramArguments"] = [
        sys.executable, "-Bu", str(directory.parents[1] / "manage.py"), "stream_portfolio",
    ]
    config["WorkingDirectory"] = str(directory.parents[1])
    log = Path.home() / "Library" / "Logs" / "portfolio-midnight.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    config["StandardOutPath"] = str(log)
    config["StandardErrorPath"] = str(log)

    label = config["Label"]
    installed = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    installed.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{label}"
    previous = installed.read_bytes() if installed.exists() else None
    payload = plistlib.dumps(config)
    loaded = run(["/bin/launchctl", "print", service], capture_output=True).returncode == 0
    if loaded and payload == previous:
        print(f"{label} is already loaded.")
        return

    candidate = installed.with_suffix(".plist.new")
    candidate.write_bytes(payload)
    run(["/usr/bin/plutil", "-lint", str(candidate)], check=True)
    if loaded:
        run(["/bin/launchctl", "bootout", service], check=True)

    candidate.replace(installed)
    launch = run(["/bin/launchctl", "bootstrap", domain, str(installed)])
    if launch.returncode:
        if previous is not None:
            installed.write_bytes(previous)
            if loaded:
                run(["/bin/launchctl", "bootstrap", domain, str(installed)], check=True)
        raise SystemExit(launch.returncode)
    run(["/bin/launchctl", "print", service], check=True, capture_output=True)
    print(f"Loaded {label}. Output goes to {log}.")


if __name__ == "__main__":
    main()
