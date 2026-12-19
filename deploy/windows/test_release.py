import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import release
from package_release import package
from sync_env import REQUIRED, dotenv_values, sync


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

    def legacy_layout(self):
        self.names = (".venv", "config", "portfolio")
        for directory in (self.root, self.active, self.target):
            for name in self.names:
                folder = directory / name
                folder.mkdir()
                (folder / "version").write_text(directory.name)

    @patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": ""})
    def test_legacy_task_follows_switch_and_rollback(self):
        self.legacy_layout()
        release.link_legacy_task(self.current)
        with patch.object(release, "task", return_value="legacy"), patch.object(release, "run_django"):
            release.activate(self.root, "1-1", True)
        for name in self.names:
            self.assertTrue((self.root / name).samefile(self.target / name))
            original = self.root / "before-versioned-deploy" / name / "version"
            self.assertEqual(original.read_text(), self.root.name)
        release.switch(self.current, self.active)
        for name in self.names:
            self.assertTrue((self.root / name).samefile(self.active / name))

    def test_fixed_task_path_loads_selected_python_and_modules(self):
        self.legacy_layout()
        for directory in (self.active, self.target):
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", directory / ".venv"], check=True)
            for package in ("config", "portfolio"):
                (directory / package / "__init__.py").write_text(f"version = {directory.name!r}")
        release.link_legacy_task(self.current)
        python = self.root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        for directory in (self.active, self.target):
            if directory == self.target:
                release.switch(self.current, directory)
            output = subprocess.check_output([
                python, "-c", "import sys, config, portfolio; from pathlib import Path; "
                "print(Path(sys.prefix).resolve().parent.name, config.version, portfolio.version)",
            ], cwd=self.root, text=True)
            self.assertEqual(output.split(), [directory.name] * 3)

    def test_partial_junction_failure_restores_original_folders(self):
        self.legacy_layout()
        create = release.junction

        def fail_second(path, target):
            if path.name == "config":
                raise PermissionError("locked")
            create(path, target)

        with patch.object(release, "junction", fail_second), self.assertRaises(PermissionError):
            release.link_legacy_task(self.current)
        for name in self.names:
            self.assertEqual((self.root / name / "version").read_text(), self.root.name)

    def test_existing_backup_is_never_replaced(self):
        self.legacy_layout()
        backup = self.root / "before-versioned-deploy" / "config"
        backup.mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            release.link_legacy_task(self.current)
        self.assertTrue(backup.is_dir())
        self.assertEqual((self.root / ".venv" / "version").read_text(), self.root.name)

    def test_deploy_denied_before_install_or_shutdown(self):
        with patch.object(release, "task", side_effect=PermissionError) as task:
            with self.assertRaises(PermissionError):
                release.activate(self.root, "3-1", False)
        task.assert_called_once_with("prepare", self.current)
        self.assertFalse((self.root / "releases" / "3-1").exists())
        self.assertTrue(self.current.samefile(self.active))

    def test_runner_cannot_register_or_reconfigure_task_via_task_script(self):
        script = Path(__file__).with_name("task.ps1").read_text()
        for command in ("Register-ScheduledTask", "Set-ScheduledTask", "SetSecurityDescriptor("):
            self.assertNotIn(command, script)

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

    def test_env_sync_preserves_local_values_and_skips_unchanged_file(self):
        path = self.root / ".env"
        path.write_text("# local\nLOCAL_ONLY=localhost\nIBKR_PORT=4002\n")
        values = dict.fromkeys(REQUIRED, "example")
        values.update(DB_ENGINE="postgresql", PLAID_TOKEN_KEY="dummy", IBKR_PORT="4001")
        sync(path, values)
        self.assertEqual(dotenv_values(path), dict(values, LOCAL_ONLY="localhost"))
        self.assertIn("# local", path.read_text())
        with patch("sync_env.set_key") as write:
            sync(path, values)
            write.assert_not_called()

    def test_invalid_sync_leaves_env_untouched(self):
        path = self.root / ".env"
        path.write_text("PLAID_TOKEN_KEY=original")
        values = dict.fromkeys(REQUIRED, "example")
        values["DB_ENGINE"] = "postgresql"
        for key in ("", "changed"):
            with self.assertRaises(ValueError):
                sync(path, dict(values, PLAID_TOKEN_KEY=key))
            self.assertEqual(path.read_text(), "PLAID_TOKEN_KEY=original")

    def test_postgres_backup_precedes_env_change(self):
        path = self.root / ".env"
        values = dict.fromkeys(REQUIRED, "example")
        values["DB_ENGINE"] = "postgresql"
        with patch("pg_database.postgres", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            sync(path, values, self.root / "backup.dump")
        self.assertFalse(path.exists())
        del values["DB_PASSWORD"]
        with self.assertRaisesRegex(ValueError, "DB_PASSWORD"):
            sync(path, values)

    def test_packaging_excludes_runtime_data(self):
        for name in ("manage.py", "requirements.txt", ".env", "portfolio/private.sqlite3"):
            file = self.root / name
            file.parent.mkdir(exist_ok=True)
            file.touch()
        stage = self.root / "stage"
        package(self.root, stage)
        self.assertEqual({p.name for p in stage.iterdir()}, {"manage.py", "requirements.txt"})
