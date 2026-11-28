import json
import tempfile
from pathlib import Path
from unittest import TestCase

from habit_agent.config import AgentSettings, example_configuration
from habit_agent.service import HabitAgent
from habit_agent.web import ingest_payload


class InboxPayloadTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        data = example_configuration()
        data["database_path"] = "journal.sqlite3"
        config_path = root / "config.json"
        config_path.write_text(json.dumps(data), encoding="utf-8")
        self.agent = HabitAgent(AgentSettings.load(config_path))

    def tearDown(self):
        self.agent.store.close()
        self.tempdir.cleanup()

    def test_stable_event_id_makes_shortcut_retries_safe(self):
        body = {
            "event_id": "shortcut-20261128-1",
            "title": "An article",
            "duration_minutes": 20,
            "device": "iPhone",
        }
        first = ingest_payload(self.agent, body)
        second = ingest_payload(self.agent, body)
        self.assertEqual(first.event_id, second.event_id)
        self.assertEqual(len(self.agent.store.all()), 1)

    def test_text_payload_uses_the_shared_quick_log_parser(self):
        activity = ingest_payload(self.agent, {"message": "20m an article #reading on iPad"})
        self.assertEqual(activity.duration_minutes, 20)
        self.assertEqual(activity.device, "iPad")
