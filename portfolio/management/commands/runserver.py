import subprocess
import sys

from django.conf import settings
from django.contrib.staticfiles.management.commands.runserver import Command as StaticServer

WORKERS = ("stream_ibkr_equities", "stream_ibkr_bonds", "stream_portfolio", "rebuild_history", "stream_paper_portfolio",
           "stream_ibkr_options", "stream_ibkr_fx")


class Command(StaticServer):
    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument("--no-workers", action="store_true", help="Start Django alone")

    def run(self, **options):
        self.children = []
        self.web_only = options.pop("no_workers")
        try:
            super().run(**options)
        finally:
            for child in self.children:
                if child.poll() is None:
                    child.terminate()
            for child in self.children:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()

    def on_bind(self, server_port):
        super().on_bind(server_port)
        if self.web_only or self.children:
            return
        for name in WORKERS:
            child = subprocess.Popen(
                [sys.executable, "-u", "manage.py", name], cwd=settings.BASE_DIR,
            )
            self.children.append(child)
            self.stdout.write(f"Started {name} (PID {child.pid})")
