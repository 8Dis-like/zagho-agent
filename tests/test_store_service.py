import json
import tempfile
from datetime import date, datetime
from pathlib import Path
from unittest import TestCase
from zoneinfo import ZoneInfo

from habit_agent.adapters import SheetRow
from habit_agent.config import AgentSettings, example_configuration
from habit_agent.domain import Activity, LprmCell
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


class StaticLprmReader:
    destination = "feishu_daily_grid:sheet-token"
    file_token = "sheet-token"

    def __init__(self, snapshots, source_prefix="test-lprm"):
        self.snapshots = snapshots
        self.source_prefix = source_prefix

    def scan(self):
        return self.snapshots

    def source_for_sheet(self, sheet_id):
        return "%s:%s" % (self.source_prefix, sheet_id)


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

    def test_lprm_monitor_baselines_then_tracks_manual_changes(self):
        original = self.lprm_cell("tab!C1", "C1", "A paper", "hash-original")
        reader = StaticLprmReader({"tab": (original,)})

        baseline = self.agent.reconcile_lprm(reader)
        self.assertEqual(baseline.baseline_cells, 1)
        self.assertFalse(baseline.has_changes)

        another = self.lprm_cell("tab!D1", "D1", "A video", "hash-video")
        added = self.agent.reconcile_lprm(StaticLprmReader({"tab": (original, another)}))
        self.assertEqual(added.added, 1)

        edited = self.lprm_cell("tab!C1", "C1", "An edited paper", "hash-edited")
        updated = self.agent.reconcile_lprm(StaticLprmReader({"tab": (edited, another)}))
        self.assertEqual(updated.updated, 1)

        removed = self.agent.reconcile_lprm(StaticLprmReader({"tab": ()}))
        self.assertEqual(removed.removed, 2)

    def test_lprm_link_metadata_recovery_is_not_reported_as_a_manual_edit(self):
        original = self.lprm_cell("tab!C1", "C1", "A paper", "hash-without-link")
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (original,)}))
        recovered = LprmCell(
            source_key="tab!C1",
            sheet_id="tab",
            cell="C1",
            local_date="2026-11-28",
            display_text="A paper",
            url="https://example.com/paper",
            content_hash="hash-with-link",
        )

        result = self.agent.reconcile_lprm(StaticLprmReader({"tab": (recovered,)}))

        self.assertEqual(result.updated, 0)
        self.assertEqual(result.conflicts, 0)

    def test_legacy_rich_text_serialization_is_normalized_without_a_false_edit(self):
        legacy = self.lprm_cell(
            "tab!C1",
            "C1",
            "[{'type': 'url', 'text': 'A paper', 'link': 'https://example.com/paper'}]",
            "legacy-rich-text-hash",
        )
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (legacy,)}))
        recovered = LprmCell(
            source_key="tab!C1",
            sheet_id="tab",
            cell="C1",
            local_date="2026-11-28",
            display_text="A paper",
            url="https://example.com/paper",
            content_hash="normalized-rich-text-hash",
        )

        result = self.agent.reconcile_lprm(StaticLprmReader({"tab": (recovered,)}))

        self.assertEqual(result.updated, 0)
        self.assertEqual(result.conflicts, 0)

    def test_lprm_monitor_records_agent_owned_manual_edits_as_conflicts(self):
        activity = self.activity("agent-owned", 20)
        self.agent.ingest(activity)
        self.agent.store.mark_delivered(
            activity.event_id,
            "feishu_daily_grid:sheet-token",
            "tab!C1",
        )
        original = self.lprm_cell("tab!C1", "C1", "A paper", "hash-original")
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (original,)}))

        changed = self.lprm_cell("tab!C1", "C1", "Edited by hand", "hash-hand-edit")
        result = self.agent.reconcile_lprm(StaticLprmReader({"tab": (changed,)}))

        self.assertEqual(result.conflicts, 1)
        self.assertIn("Agent-owned cells changed manually: 1", self.agent.render_lprm_monitor_update(result))

    def test_lprm_events_are_processed_only_after_reconciliation(self):
        original = self.lprm_cell("tab!C1", "C1", "A paper", "hash-original")
        self.assertTrue(self.agent.store.record_lprm_event("event-1", "sheet-token", datetime.now(self.tz)))
        event_ids = self.agent.store.pending_lprm_event_ids("sheet-token")

        result = self.agent.reconcile_lprm(StaticLprmReader({"tab": (original,)}), event_ids=event_ids)

        self.assertEqual(result.event_triggers_processed, 1)
        self.assertEqual(self.agent.store.pending_lprm_event_ids("sheet-token"), [])

    def test_lprm_event_completion_batches_a_large_queue(self):
        now = datetime.now(self.tz)
        event_ids = []
        for number in range(1_001):
            event_id = "event-%04d" % number
            event_ids.append(event_id)
            self.assertTrue(self.agent.store.record_lprm_event(event_id, "sheet-token", now))

        self.assertEqual(self.agent.store.mark_lprm_events_processed(event_ids, now), 1_001)
        self.assertEqual(self.agent.store.pending_lprm_event_ids("sheet-token"), [])

    def test_lprm_changes_are_queued_until_a_notification_is_delivered(self):
        original = self.lprm_cell("tab!C1", "C1", "A paper", "hash-original")
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (original,)}))
        changed = self.lprm_cell("tab!C1", "C1", "An edited paper", "hash-edited")
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (changed,)}))

        notifications = self.agent.store.pending_lprm_notifications()
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0].result.updated, 1)
        self.agent.store.record_lprm_notification_failure(
            notifications[0].notification_id, datetime.now(self.tz), "temporary Feishu failure"
        )
        self.assertEqual(len(self.agent.store.pending_lprm_notifications()), 1)
        self.agent.store.mark_lprm_notification_delivered(
            notifications[0].notification_id, datetime.now(self.tz)
        )
        self.assertEqual(self.agent.store.pending_lprm_notifications(), [])

    def test_lprm_source_namespace_keeps_workbooks_independent(self):
        first = self.lprm_cell("workbook-one:tab!C1", "C1", "First", "hash-first")
        second = self.lprm_cell("workbook-two:tab!C1", "C1", "Second", "hash-second")
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (first,)}, "workbook-one"))
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (second,)}, "workbook-two"))

        changed = self.lprm_cell("workbook-one:tab!C1", "C1", "First edited", "hash-first-edit")
        result = self.agent.reconcile_lprm(StaticLprmReader({"tab": (changed,)}, "workbook-one"))

        self.assertEqual(result.updated, 1)
        self.assertEqual(result.added, 0)
        self.assertEqual(result.removed, 0)

    def test_expected_agent_write_reusing_a_removed_cell_is_not_a_manual_change(self):
        original = self.lprm_cell("tab!C1", "C1", "Manual item", "hash-manual")
        self.agent.reconcile_lprm(StaticLprmReader({"tab": (original,)}))
        self.agent.reconcile_lprm(StaticLprmReader({"tab": ()}))

        activity = self.activity("reused-cell", 20)
        self.agent.ingest(activity)
        self.agent.store.mark_delivered(
            activity.event_id,
            "feishu_daily_grid:sheet-token",
            "tab!C1",
            expected_content_hash="hash-agent",
        )
        agent_write = self.lprm_cell("tab!C1", "C1", "Agent item", "hash-agent")
        result = self.agent.reconcile_lprm(StaticLprmReader({"tab": (agent_write,)}))

        self.assertEqual(result.updated, 0)
        self.assertEqual(result.conflicts, 0)

    def test_remote_lock_is_shared_across_store_connections(self):
        another_store = ActivityStore(self.settings.database_path)
        try:
            self.assertTrue(self.agent.store.try_acquire_remote_lock("workbook", "first"))
            self.assertFalse(another_store.try_acquire_remote_lock("workbook", "second"))
            self.agent.store.release_remote_lock("workbook", "first")
            self.assertTrue(another_store.try_acquire_remote_lock("workbook", "second"))
        finally:
            another_store.close()

    @staticmethod
    def lprm_cell(source_key, cell, text, content_hash):
        return LprmCell(
            source_key=source_key,
            sheet_id="tab",
            cell=cell,
            local_date="2026-11-28",
            display_text=text,
            content_hash=content_hash,
        )
