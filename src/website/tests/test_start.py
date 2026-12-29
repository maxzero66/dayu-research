from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from src.website import start


class StartTests(unittest.TestCase):
    def test_match_actual_project_and_release_with_spaces(self):
        root = Path('/tmp/项目 A')
        release = root / 'output/web/research/release-old'
        line = f' 42 python {release}/entry.py web {release}/runtime.json'
        other = line.replace('项目 A', '项目 B')
        with patch.object(start.subprocess, 'check_output', return_value=line + '\n' + other):
            self.assertEqual(start.running(root), {'web': (42, release)})
        with patch.object(start.subprocess, 'check_output', return_value=line + '\n' + line):
            with self.assertRaises(RuntimeError):
                start.running(root)

    def test_pending_work_prevents_restart_without_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            path = state / 'jobs/requests.sqlite3'
            start.check_queue(state, 'agent')
            self.assertFalse(path.exists())
            path.parent.mkdir()
            db = sqlite3.connect(path)
            for role, table, status in [('agent', 'jobs', 'queued'), ('scheduler-bridge', 'requests', 'dispatching')]:
                db.execute(f'CREATE TABLE {table} (status TEXT)')
                db.execute(f'INSERT INTO {table} VALUES (?)', (status,))
                db.commit()
                with self.assertRaisesRegex(RuntimeError, status):
                    start.check_queue(state, role)
                self.assertEqual(db.execute(f'SELECT status FROM {table}').fetchone(), (status,))
            db.close()

    def test_one_shot_even_if_helper_restarts(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(start.subprocess, 'Popen') as popen:
            control = Path(directory)
            (control / 'web-state').mkdir()
            (control / 'ticket').touch()
            popen.return_value.pid = 42
            with patch.object(start.os, 'umask'):
                start.spawn(control, 'web', control)
                with self.assertRaises(FileNotFoundError):
                    start.spawn(control, 'web', control)
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0], [str(control / 'start-web')])
            self.assertTrue(popen.call_args.kwargs['start_new_session'])

    def test_failed_handoff_removes_only_its_label(self):
        def fail(argv, **kwargs):
            if argv[1] == 'submit':
                Path(argv[argv.index('-e') + 1]).write_text('denied')
        with patch.object(start.subprocess, 'run', side_effect=fail) as run:
            with self.assertRaisesRegex(RuntimeError, 'denied'):
                start.launch(Path('/tmp/unused'), 'web')
            label = run.call_args_list[0].args[0][3]
            run.assert_called_with(['/bin/launchctl', 'remove', label], check=True)
