"""Run with the release interpreter so psycopg and dotenv are available."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import psycopg
from dotenv import dotenv_values


def postgres(config, backup=None):
    params = {k: config["DB_" + k.upper()] for k in ("host", "port", "user", "password")}
    params["dbname"] = config["DB_NAME"]
    with psycopg.connect(**params, connect_timeout=10, autocommit=True) as db:
        version = db.info.server_version // 10000
        applied = db.execute("SELECT app,name FROM django_migrations ORDER BY app,name").fetchall()
        db.execute("SELECT 1 FROM django_session WHERE expire_date > now() LIMIT 0")
    folder = Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "PostgreSQL" / str(version) / "bin"
    dump = folder / "pg_dump.exe" if folder.is_dir() else shutil.which("pg_dump")
    if not dump:
        raise RuntimeError(f"Install PostgreSQL {version} client tools or add them to PATH")
    env = dict(os.environ, PGHOST=params["host"], PGPORT=params["port"], PGUSER=params["user"],
               PGPASSWORD=params["password"], PGDATABASE=params["dbname"], PGCONNECT_TIMEOUT="10")
    if backup:
        backup.parent.mkdir(exist_ok=True)
        restore = Path(dump).with_name("pg_restore.exe" if os.name == "nt" else "pg_restore")
        staged = backup.with_suffix(".partial")
        try:
            subprocess.run([dump, "-w", "-Fc", "-f", staged], env=env, check=True)
            subprocess.run([restore, "--exit-on-error", "-f", os.devnull, staged], check=True)
            staged.replace(backup)
        finally:
            staged.unlink(missing_ok=True)
    else:
        ddl = subprocess.check_output([dump, "-w", "--schema-only"], env=env)
        # pg_dump generates a random psql restriction key on every run.
        ddl = re.sub(rb"(?m)^\\(?:un)?restrict .*", b"", ddl)
        return "pg:" + hashlib.sha256(ddl + repr(applied).encode()).hexdigest()


if __name__ == "__main__":
    print(postgres(dotenv_values(sys.argv[1])))
