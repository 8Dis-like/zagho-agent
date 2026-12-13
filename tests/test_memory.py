import json
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import TestCase
from zoneinfo import ZoneInfo

from habit_agent.config import AgentSettings, example_configuration
from habit_agent.domain import Activity, LprmCell
from habit_agent.memory import export_monthly_evidence, known_months, render_collector_status, validate_month
from habit_agent.store import ActivityStore


class DurableMemoryTests(TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        payload = example_configuration()
        payload["database_path"] = "journal.sqlite3"
        config_path = root / "config.json"
        config_path.write_text(json.dumps(payload), encoding="utf-8")
        self.settings = AgentSettings.load(config_path)
        self.store = ActivityStore(self.settings.database_path)
        self.timezone = ZoneInfo("Asia/Shanghai")
        self.output_dir = root / "memory"

    def tearDown(self):
        self.store.close()
        self.tempdir.cleanup()

    def test_export_is_aggregate_only_deterministic_and_does_not_infer_lprm_time(self):
        secret_title = "SECRET MATERIAL TITLE"
        secret_url = "https://private.example/secret"
        secret_note = "SECRET NOTE"
        secret_id = "secret-event-id"
        self.store.add(
            Activity(
                event_id=secret_id,
                occurred_at=datetime(2026, 11, 15, 22, 15, tzinfo=self.timezone),
                duration_minutes=35,
                title=secret_title,
                url=secret_url,
                notes=secret_note,
                category="reading",
                device="iPad",
                metadata={"private": "SECRET METADATA"},
            )
        )
        self.store.reconcile_lprm_cells(
            source="private-lprm",
            sheet_id="november",
            cells=(
                LprmCell(
                    source_key="private-lprm:november!C15",
                    sheet_id="november",
                    cell="C15",
                    local_date="2026-11-15",
                    display_text="SECRET LPRM TITLE",
                    url="https://private.example/lprm",
                    content_hash="lprm-secret-hash",
                ),
            ),
            destination="fake-sheet",
            observed_at=datetime(2026, 11, 15, 23, 0, tzinfo=self.timezone),
        )

        first = export_monthly_evidence(
            self.store,
            timezone=self.timezone,
            timezone_name="Asia/Shanghai",
            month="2026-11",
            output_dir=self.output_dir,
        )
        rendered = first.path.read_text(encoding="utf-8")

        self.assertTrue(first.changed)
        self.assertEqual(first.activity_count, 1)
        self.assertEqual(first.lprm_observations, 1)
        self.assertIn("| Explicit timed activities | 1 |", rendered)
        self.assertIn("| Explicit timed minutes | 35 |", rendered)
        self.assertIn("| Active LPRM material observations | 1 |", rendered)
        self.assertIn("LPRM observations count non-empty journal cells", rendered)
        for private_value in (
            secret_title,
            secret_url,
            secret_note,
            secret_id,
            "SECRET METADATA",
            "SECRET LPRM TITLE",
            "lprm-secret-hash",
            "C15",
        ):
            self.assertNotIn(private_value, rendered)

        second = export_monthly_evidence(
            self.store,
            timezone=self.timezone,
            timezone_name="Asia/Shanghai",
            month="2026-11",
            output_dir=self.output_dir,
            write=False,
        )
        self.assertFalse(second.changed)

    def test_export_uses_configured_local_month_instead_of_utc(self):
        self.store.add(
            Activity(
                event_id="timezone-boundary",
                occurred_at=datetime(2026, 11, 30, 16, 30, tzinfo=ZoneInfo("UTC")),
                duration_minutes=20,
                title="Private title",
                category="reading",
                device="MacBook",
            )
        )

        november = export_monthly_evidence(
            self.store,
            timezone=self.timezone,
            timezone_name="Asia/Shanghai",
            month="2026-11",
            output_dir=self.output_dir,
        )
        december = export_monthly_evidence(
            self.store,
            timezone=self.timezone,
            timezone_name="Asia/Shanghai",
            month="2026-12",
            output_dir=self.output_dir,
        )

        self.assertEqual(november.activity_count, 0)
        self.assertEqual(december.activity_count, 1)
        self.assertIn("| 2026-12-01 | 1 | 20 |", december.path.read_text(encoding="utf-8"))

    def test_validate_month_rejects_ambiguous_values(self):
        self.assertEqual(validate_month("2026-01"), "2026-01")
        with self.assertRaisesRegex(ValueError, "YYYY-MM"):
            validate_month("2026-13")
        with self.assertRaisesRegex(ValueError, "YYYY-MM"):
            validate_month("2026-1")

    def test_collector_coverage_requires_every_configured_tab(self):
        scanned_first = datetime(2026, 12, 6, 20, 30, tzinfo=self.timezone)
        scanned_second = datetime(2026, 12, 6, 20, 31, tzinfo=self.timezone)
        tabs = ("private-sheet:november", "private-sheet:december")
        self.store.reconcile_lprm_cells(
            source=tabs[0], sheet_id="november", cells=(), destination="fixture", observed_at=scanned_first
        )
        self.assertIsNone(self.store.last_lprm_coverage_at(tabs))
        self.store.reconcile_lprm_cells(
            source=tabs[1], sheet_id="december", cells=(), destination="fixture", observed_at=scanned_second
        )
        coverage = self.store.last_lprm_coverage_at(tabs)
        self.assertEqual(coverage, scanned_first)
        status = render_collector_status(coverage, self.timezone, 900)
        self.assertIn("2026-12-06T20:30:00+08:00", status)
        self.assertNotIn("private-sheet", status)

    def test_known_months_includes_lprm_activity_and_requested_current_month(self):
        self.store.add(
            Activity(
                event_id="december",
                occurred_at=datetime(2026, 12, 2, 8, 0, tzinfo=self.timezone),
                duration_minutes=10,
                title="Private title",
                category="reading",
                device="MacBook",
            )
        )
        self.store.reconcile_lprm_cells(
            source="private-lprm",
            sheet_id="november",
            cells=(
                LprmCell(
                    source_key="private-lprm:november!C15",
                    sheet_id="november",
                    cell="C15",
                    local_date="2026-11-15",
                    display_text="Private LPRM title",
                    content_hash="private-hash",
                ),
            ),
            destination="fake-sheet",
            observed_at=datetime(2026, 11, 15, 23, 0, tzinfo=self.timezone),
        )

        self.assertEqual(
            known_months(self.store, self.timezone, include="2027-01"),
            ("2026-11", "2026-12", "2027-01"),
        )
