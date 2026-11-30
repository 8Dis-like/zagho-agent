import argparse
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from habit_agent.cli import _monitor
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
