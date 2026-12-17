"""Stage application files only, excluding local state and deployment credentials."""
import shutil
import sys
from pathlib import Path


def package(source, destination):
    destination.mkdir()
    for name in ("manage.py", "requirements.txt"):
        shutil.copy2(source / name, destination)
    for folder in ("config", "portfolio", "deploy/windows"):
        for file in (source / folder).rglob("*"):
            if file.suffix not in {".py", ".html", ".js", ".css", ".ps1"} or not file.is_file():
                continue
            target = destination / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)


if __name__ == "__main__":
    package(Path.cwd(), Path(sys.argv[1]))
