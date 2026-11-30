import json
import tempfile
from http import HTTPStatus
from pathlib import Path
from unittest import TestCase

from habit_agent.config import AgentSettings, example_configuration
from habit_agent.service import HabitAgent
from habit_agent.web import ingest_payload, process_feishu_event


class RecordingLprmEventProcessor:
    file_token = "sheet-token"

    def __init__(self):
        self.event_ids = []

    def enqueue(self, event_id):
        self.event_ids.append(event_id)
        return True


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

    def test_feishu_event_endpoint_verifies_and_queues_only_lprm_edits(self):
        processor = RecordingLprmEventProcessor()
        status, challenge = process_feishu_event(
            {"type": "url_verification", "token": "feishu-secret", "challenge": "check-me"},
            processor=processor,
            verification_token="feishu-secret",
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(challenge, {"challenge": "check-me"})

        status, event = process_feishu_event(
            {
                "token": "feishu-secret",
                "header": {"event_type": "drive.file.edit_v1", "event_id": "event-1"},
                "event": {"file_token": "sheet-token", "file_type": "sheet"},
            },
            processor=processor,
            verification_token="feishu-secret",
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(event, {})
        self.assertEqual(processor.event_ids, ["event-1"])

        status, body = process_feishu_event(
            {"type": "url_verification", "token": "wrong", "challenge": "nope"},
            processor=processor,
            verification_token="feishu-secret",
        )
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertEqual(body, {"error": "invalid Feishu event token"})
