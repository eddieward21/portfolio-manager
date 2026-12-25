from unittest.mock import patch

from django.core.management import get_commands, load_command_class
from django.test import SimpleTestCase

from portfolio.management.commands.runserver import StaticServer, WORKERS

class WorkerTests(SimpleTestCase):
    @patch.object(StaticServer, "on_bind")
    @patch("portfolio.management.commands.runserver.subprocess.Popen")
    def test_lifecycle(self, spawn, bind):
        command = load_command_class(get_commands()["runserver"], "runserver")
        spawn.return_value.poll.return_value = None

        def serve():
            command.on_bind(8000)
            command.on_bind(8000)

        with patch.object(StaticServer, "run", side_effect=serve):
            command.run(no_workers=True)
            spawn.assert_not_called()
            command.run(no_workers=False)
        self.assertEqual([c.args[0][-1] for c in spawn.call_args_list], list(WORKERS))
        self.assertEqual(spawn.return_value.terminate.call_count, len(WORKERS))
        self.assertEqual(spawn.return_value.wait.call_count, len(WORKERS))
