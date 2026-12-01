import argparse
import contextlib
import io
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from habit_agent.cli import _monitor, main
from habit_agent.config import AgentSettings, example_configuration
from habit_agent.service import HabitAgent


class UnsubscribedReader:
    def __init__(self, _sheet):
        pass

    def edit_event_subscription(self):
        return {"is_subscribe": False}


class MonitorCliTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        payload = example_configuration()
        payload["database_path"] = "journal.sqlite3"
        payload["sheet"]["enabled"] = True
        payload["monitor"]["enabled"] = True
        config_path = root / "config.json"
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        self.agent = HabitAgent(AgentSettings.load(config_path))

    def tearDown(self):
        self.agent.store.close()
        self.tempdir.cleanup()

    def test_subscription_status_rejects_an_unsubscribed_workbook(self):
        args = argparse.Namespace(
            subscribe_events=False,
            subscription_status=True,
            send=False,
            loop=False,
        )
        with patch("habit_agent.cli.FeishuLprmReader", UnsubscribedReader):
            with self.assertRaisesRegex(RuntimeError, "not subscribed"):
                _monitor(self.agent, args)


class MaintenanceCliTests(TestCase):
    def test_clear_monitor_output_requires_the_post_check_in_guard(self):
        with tempfile.TemporaryDirectory() as raw_tempdir:
            root = Path(raw_tempdir)
            payload = example_configuration()
            config_path = root / "habit-agent.json"
            config_path.write_text(json.dumps(payload), encoding="utf-8")
            data_dir = root / ".data"
            data_dir.mkdir()
            log_path = data_dir / "monitor.out.log"
            log_path.write_text("old monitor output\n", encoding="utf-8")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = main([
                    "--config",
                    str(config_path),
                    "maintenance",
                    "clear-monitor-output",
                ])
            self.assertEqual(result, 2)
            self.assertIn("--after-hlens-check-in", stderr.getvalue())
            self.assertEqual(log_path.read_text(encoding="utf-8"), "old monitor output\n")

    def test_clear_monitor_output_reports_its_narrow_scope(self):
        with tempfile.TemporaryDirectory() as raw_tempdir:
            root = Path(raw_tempdir)
            payload = example_configuration()
            config_path = root / "habit-agent.json"
            config_path.write_text(json.dumps(payload), encoding="utf-8")
            data_dir = root / ".data"
            data_dir.mkdir()
            log_path = data_dir / "monitor.out.log"
            log_path.write_text("old monitor output\n", encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = main([
                    "--config",
                    str(config_path),
                    "maintenance",
                    "clear-monitor-output",
                    "--after-hlens-check-in",
                ])

            self.assertEqual(result, 0)
            self.assertEqual(log_path.read_text(encoding="utf-8"), "")
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["scope"], "diagnostic_stdout_only")
            self.assertEqual(report["status"], "cleared")
