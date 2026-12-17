import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import release
from package_release import package


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = self.root / "db.sqlite3"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("CREATE TABLE django_migrations(app, name); CREATE TABLE holdings(amount);")
        self.target = self.verified(1)
        self.active = self.verified(2)
        self.current = self.root / "current"
        release.switch(self.current, self.active)

    def verified(self, number):
        path = self.root / "releases" / f"{number}-1"
        path.mkdir(parents=True)
        marker = {"sha": "abc", "schema": release.schema(self.db)}
        (path / "verified.json").write_text(json.dumps(marker))
        return path

    @patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""})
    def test_rollback_preserves_new_records(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("INSERT INTO holdings VALUES (250);")
        # Keep real junction operations, mock only Django and Task Scheduler.
        with patch.object(release, "task") as task, patch.object(release, "run_django") as django:
            release.activate(self.root, "1-1", True)
        self.assertEqual([c.args[0] for c in task.call_args_list], ["prepare", "stop", "start"])
        self.assertEqual(django.call_args_list[0].args[1:], ("migrate", "--check"))
        self.assertTrue(self.current.samefile(self.target))
        self.assertTrue(self.active.is_dir())
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT amount FROM holdings").fetchone(), (250,))

    def test_task_access_denied_leaves_running_release_alone(self):
        with patch.object(release, "task", side_effect=PermissionError) as task, patch.object(release, "run_django"):
            with self.assertRaises(PermissionError):
                release.activate(self.root, "1-1", True)
        task.assert_called_once_with("prepare", self.current)
        self.assertTrue(self.current.samefile(self.active))

    def test_unknown_and_incompatible_targets_do_not_stop_app(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("INSERT INTO django_migrations VALUES ('portfolio', '0010');")
        with patch.object(release, "task") as task:
            for version in ("../1-1", "9-1", "1-1"):
                with self.assertRaises((ValueError, RuntimeError)):
                    release.activate(self.root, version, True)
            task.assert_not_called()
        self.assertTrue(self.current.samefile(self.active))

    def test_backup_and_retention(self):
        backup = self.root / "backups/before-2-1.sqlite3"
        release.backup(self.db, backup)
        self.assertEqual(release.schema(self.db), release.schema(backup))
        for number in range(3, 9):
            self.verified(number)
        release.prune(self.root, self.active)
        self.assertEqual(len(list(self.active.parent.iterdir())), 5)
        self.assertTrue(self.current.samefile(self.active))

    def test_preserve_real_current_directory(self):
        folder = self.root / "other"
        folder.mkdir()
        with self.assertRaises(RuntimeError):
            release.switch(folder, self.target)
        self.assertTrue(folder.is_dir())

    def test_packaging_excludes_runtime_data(self):
        for name in ("manage.py", "requirements.txt", ".env", "portfolio/private.sqlite3"):
            file = self.root / name
            file.parent.mkdir(exist_ok=True)
            file.touch()
        stage = self.root / "stage"
        package(self.root, stage)
        self.assertEqual({p.name for p in stage.iterdir()}, {"manage.py", "requirements.txt"})
