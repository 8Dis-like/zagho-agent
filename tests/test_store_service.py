import json
import tempfile
from datetime import date, datetime
from pathlib import Path
from unittest import TestCase
from zoneinfo import ZoneInfo

from habit_agent.adapters import SheetRow
from habit_agent.config import AgentSettings, example_configuration
from habit_agent.domain import Activity
from habit_agent.service import HabitAgent
from habit_agent.store import ActivityStore


class RecordingWriter:
    destination = "fake-sheet"

    def __init__(self):
        self.rows = []

    def append(self, row: SheetRow) -> str:
        self.rows.append(row)
        return "row-%s" % len(self.rows)


class CursorRecordingSource:
    name = "demo-device"

    def __init__(self, activities, next_cursor):
        self.activities = activities
        self.next_cursor = next_cursor
        self.received_cursors = []

    def collect(self, cursor):
        self.received_cursors.append(cursor)
        return tuple(self.activities), self.next_cursor


class StoreAndServiceTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        payload = example_configuration()
        payload["database_path"] = "journal.sqlite3"
        config_path = root / "config.json"
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        self.settings = AgentSettings.load(config_path)
        self.agent = HabitAgent(self.settings)
        self.tz = ZoneInfo("Asia/Shanghai")

    def tearDown(self):
        self.agent.store.close()
        self.tempdir.cleanup()

    def activity(self, event_id, minutes, category="reading", device="MacBook"):
        return Activity(
            event_id=event_id,
            occurred_at=datetime(2026, 11, 28, 8, 30, tzinfo=self.tz),
            duration_minutes=minutes,
            title="Material " + event_id,
            category=category,
            device=device,
        )

    def test_store_is_idempotent_and_summarizes_in_local_time(self):
        self.assertTrue(self.agent.ingest(self.activity("one", 25)))
        self.assertFalse(self.agent.ingest(self.activity("one", 25)))
        self.assertTrue(self.agent.ingest(self.activity("two", 40, "watching", "iPad")))

        summary = self.agent.daily_summary(date(2026, 11, 28))
        self.assertEqual(summary.activity_count, 2)
        self.assertEqual(summary.total_minutes, 65)
        self.assertEqual([(total.category, total.minutes) for total in summary.by_category], [("watching", 40), ("reading", 25)])
        self.assertIn("65m across 2 materials", self.agent.render_digest(date(2026, 11, 28)))

    def test_sheet_delivery_is_recorded_only_after_writer_accepts(self):
        self.agent.ingest(self.activity("one", 20))
        writer = RecordingWriter()

        first = self.agent.sync_sheet(writer)
        second = self.agent.sync_sheet(writer)

        self.assertEqual(first.delivered, 1)
        self.assertEqual(second.delivered, 0)
        self.assertEqual(len(writer.rows), 1)
        self.assertEqual(writer.rows[0].values["event_id"], "one")

    def test_collector_port_commits_its_cursor_after_ingestion(self):
        source = CursorRecordingSource([self.activity("from-device", 15)], "cursor-1")
        result = self.agent.collect(source)

        self.assertEqual(result.accepted, 1)
        self.assertEqual(result.seen, 1)
        self.assertEqual(source.received_cursors, [None])
        self.assertEqual(self.agent.store.get_cursor("demo-device"), "cursor-1")
