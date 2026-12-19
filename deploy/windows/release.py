"""Install a tested release or select a previously verified local version."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

ROOT = Path(r"C:\apps\portfolio-manager")
SOURCE = Path(__file__).resolve().parents[2]
RELEASE_ID = re.compile(r"[0-9]+-[0-9]+")


def schema(db):
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        ddl = conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        applied = conn.execute("SELECT app,name FROM django_migrations ORDER BY app,name").fetchall()
    return hashlib.sha256(json.dumps([ddl, applied]).encode()).hexdigest()


def backup(db, destination):
    destination.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(db)) as source, closing(sqlite3.connect(destination)) as copy:
        source.backup(copy)
        if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("SQLite backup failed verification")


def junction(path, target):
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", path, target], check=True)
    else:
        path.symlink_to(target, target_is_directory=True)


def switch(current, target):
    # Stage first. Never delete the current directory or its contents.
    staged = current.with_name("current.next")
    old = current.with_name("current.previous")
    if os.path.lexists(current) and not (current.is_junction() or current.is_symlink()):
        raise RuntimeError("current is not a release link")
    if os.path.lexists(old):
        raise RuntimeError("Inspect current.previous before retrying")
    junction(staged, target)
    if os.path.lexists(current):
        current.rename(old)
    try:
        staged.rename(current)
    except OSError:
        if os.path.lexists(old):
            old.rename(current)
        raise
    if old.is_junction():
        old.rmdir()
    elif old.is_symlink():
        old.unlink()


def link_legacy_task(current):
    """Keep the original task paths stable, including its Python interpreter."""
    root = current.parent
    backup_dir = root / "before-versioned-deploy"
    backup_dir.mkdir(exist_ok=True)
    if backup_dir.is_junction() or backup_dir.is_symlink():
        raise RuntimeError("Expected a local backup directory")
    changes = []
    try:
        for name in (".venv", "config", "portfolio"):
            path, target, saved = root / name, current / name, backup_dir / name
            if not target.is_dir():
                raise RuntimeError(f"Missing release directory: {target}")
            if path.is_junction() or path.is_symlink():
                if not path.samefile(target):
                    raise RuntimeError(f"Unexpected link: {path}")
                continue
            if path.exists():
                if not path.is_dir() or os.path.lexists(saved):
                    raise RuntimeError(f"Cannot preserve original directory: {path}")
                path.rename(saved)
            else:
                saved = None
            changes.append((path, saved))
            junction(path, target)
            if not path.samefile(target):
                raise RuntimeError(f"Incorrect link: {path}")
    except Exception:
        for path, saved in reversed(changes):
            if path.is_junction():
                path.rmdir()
            elif path.is_symlink():
                path.unlink()
            if saved:
                saved.rename(path)
        raise


def prune(root, active):
    verified = [p for p in (root / "releases").iterdir()
                if RELEASE_ID.fullmatch(p.name) and not p.is_junction() and not p.is_symlink()
                and p != active and (p / "verified.json").is_file()]
    verified.sort(key=lambda p: (p / "verified.json").stat().st_mtime, reverse=True)
    for path in verified[4:]:
        shutil.rmtree(path)
    for path in (root / "backups").glob("before-*"):
        if path.suffix in (".sqlite3", ".dump") and path.stat().st_mtime < time.time() - 30 * 86400:
            path.unlink()


def task(mode, current):
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", Path(__file__).with_name("task.ps1"), mode, current],
        check=True, text=True, stdout=subprocess.PIPE if mode == "prepare" else None,
    )
    if mode == "prepare":
        layout = result.stdout.strip()
        if layout not in {"legacy", "current"}:
            raise RuntimeError("Unknown scheduled task layout")
        return layout


def run_django(release, *args):
    subprocess.run([release / ".venv/Scripts/python.exe", "manage.py", *args], cwd=release, check=True)


def activate(root, version, rollback):
    if not RELEASE_ID.fullmatch(version):
        raise ValueError("Expected a release ID such as 103-1")
    release = root / "releases" / version
    current = root / "current"
    db = root / "db.sqlite3"
    marker = release / "verified.json"
    python = release / ".venv/Scripts/python.exe"

    def fingerprint():
        if not use_postgres:
            return schema(db)
        return subprocess.check_output([python, release / "deploy/windows/pg_database.py", root / ".env"],
                                       text=True).strip()

    if rollback:
        if release.is_junction() or release.is_symlink() or not marker.is_file():
            raise ValueError("Select a verified local release")
        expected = json.loads(marker.read_text())["schema"]
        use_postgres = expected.startswith("pg:")
        if fingerprint() != expected:
            raise RuntimeError("Database schema differs. Rollback blocked before stopping Django.")
        run_django(release, "migrate", "--check")
        layout = task("prepare", current)
    else:
        layout = task("prepare", current)
        config = os.environ.pop("PORTFOLIO_CONFIG")
        use_postgres = json.loads(config).get("DB_ENGINE") == "postgresql"
        shutil.copytree(SOURCE, release, ignore=shutil.ignore_patterns("wheels", "__pycache__"))
        (release / ".deployed").touch()
        subprocess.run([sys.executable, "-m", "venv", release / ".venv"], check=True)
        subprocess.run([python, "-m", "pip", "install", "--no-index", "--find-links", SOURCE / "wheels",
                        "-r", "requirements.txt", "waitress>=3,<4"], cwd=release, check=True)
        subprocess.run([python, Path(__file__).with_name("sync_env.py"), root / ".env",
                        root / "backups" / f"before-{version}.dump"], input=config.encode("utf-8"), check=True)
        run_django(release, "collectstatic", "--noinput")
    run_django(release, "check")
    if not rollback and not use_postgres and db.exists():
        backup(db, root / "backups" / f"before-{version}.sqlite3")
    task("stop", current)
    if not rollback:
        run_django(release, "migrate", "--noinput")
        deployed_schema = fingerprint()
    switch(current, release)
    if layout == "legacy":
        link_legacy_task(current)
    task("start", current)
    if not rollback:
        marker.write_text(json.dumps({"sha": os.environ["GITHUB_SHA"], "schema": deployed_schema}))
        prune(root, release)
    message = f"Active release **{version}** at commit {json.loads(marker.read_text())['sha']}"
    print(message)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            print(message, file=output)


if __name__ == "__main__":
    mode, version = sys.argv[1:]
    if mode not in ("deploy", "rollback"):
        raise ValueError(mode)
    activate(ROOT, version, mode == "rollback")
