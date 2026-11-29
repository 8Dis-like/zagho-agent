from datetime import timezone
from unittest import TestCase

from habit_agent.adapters import SheetRow
from habit_agent.config import SheetConfig
from habit_agent.feishu import FeishuAPIError, FeishuDailyGridWriter, FeishuSheetsWriter, column_label, column_number


class InspectableWriter(FeishuSheetsWriter):
    def __init__(self, config, column_values):
        super().__init__(config, environ={"FEISHU_ACCESS_TOKEN": "token"})
        self.column_values = column_values
        self.writes = []

    def _get_column(self, column):
        return self.column_values.get(column, [])

    def _put_cell(self, column, row_number, value):
        self.writes.append((column, row_number, value))


class TokenInspectableWriter(FeishuSheetsWriter):
    def __init__(self, config, response):
        super().__init__(
            config,
            environ={"FEISHU_APP_ID": "cli_example", "FEISHU_APP_SECRET": "secret-example"},
            now=lambda: 1000,
        )
        self.response = response
        self.requests = []

    def _oauth_request(self, payload):
        self.requests.append(payload)
        return self.response


class InspectableDailyGridWriter(FeishuDailyGridWriter):
    def __init__(self, config, matrix):
        super().__init__(config, environ={"FEISHU_ACCESS_TOKEN": "token"}, timezone=timezone.utc)
        self.matrix = matrix
        self.ranges = []
        self.writes = []

    def _get_range(self, sheet_id, range_ref):
        self.ranges.append((sheet_id, range_ref))
        return self.matrix

    def _put_value(self, sheet_id, column, row_number, value):
        self.writes.append((sheet_id, column, row_number, value))


class FeishuWriterTests(TestCase):
    def setUp(self):
        self.config = SheetConfig(
            enabled=True,
            provider="feishu_sheets",
            api_base_url="https://open.feishu.cn/open-apis",
            access_token_env="FEISHU_ACCESS_TOKEN",
            app_id_env="FEISHU_APP_ID",
            app_secret_env="FEISHU_APP_SECRET",
            spreadsheet_token="sheet-token",
            sheet_id="tab1",
            header_row=1,
            first_data_row=2,
            columns={
                "occurred_at": "A",
                "title": "B",
                "url": "C",
                "duration_minutes": "D",
                "category": "E",
                "device": "F",
                "notes": "G",
                "event_id": "H",
            },
        )
        self.row = SheetRow(
            values={
                "occurred_at": "2026-11-28T09:00+08:00",
                "title": "A paper",
                "url": "https://example.com",
                "duration_minutes": "30",
                "category": "Reading",
                "device": "MacBook",
                "notes": "",
                "event_id": "new-event",
            },
            category_color="#4F8EF7",
        )

    def test_column_labels_support_multiple_letters(self):
        self.assertEqual(column_number("A"), 1)
        self.assertEqual(column_number("Z"), 26)
        self.assertEqual(column_number("AA"), 27)
        self.assertEqual(column_label(27), "AA")

    def test_existing_event_is_not_written_twice(self):
        writer = InspectableWriter(self.config, {"H": ["", "new-event"], "B": ["old", "new"]})
        self.assertEqual(writer.append(self.row), "tab1!3")
        self.assertEqual(writer.writes, [])

    def test_next_row_considers_old_rows_and_marks_event_last(self):
        writer = InspectableWriter(self.config, {"H": ["", ""], "B": ["old", "", "older"]})
        self.assertEqual(writer.append(self.row), "tab1!5")
        self.assertEqual(len(writer.writes), 8)
        self.assertEqual(writer.writes[-1], ("H", 5, "new-event"))

    def test_current_oauth_client_credentials_token_is_cached(self):
        writer = TokenInspectableWriter(
            self.config,
            {"access_token": "jwt-token", "expires_in": 1800},
        )

        self.assertEqual(writer._token(), "jwt-token")
        self.assertEqual(
            writer.requests,
            [
                {
                    "grant_type": "client_credentials",
                    "client_id": "cli_example",
                    "client_secret": "secret-example",
                }
            ],
        )
        self.assertEqual(writer._cached_token, ("jwt-token", 2740))

    def test_legacy_token_response_remains_compatible(self):
        writer = TokenInspectableWriter(
            self.config,
            {"tenant_access_token": "legacy-token", "expire": 120},
        )

        self.assertEqual(writer._token(), "legacy-token")
        self.assertEqual(writer._cached_token, ("legacy-token", 1060))

    def test_direct_access_token_bypasses_app_credential_exchange(self):
        writer = FeishuSheetsWriter(
            self.config,
            environ={"FEISHU_ACCESS_TOKEN": "manual-test-token"},
        )

        self.assertEqual(writer._token(), "manual-test-token")


class FeishuDailyGridWriterTests(TestCase):
    def setUp(self):
        self.config = SheetConfig(
            enabled=True,
            provider="feishu_sheets",
            api_base_url="https://open.feishu.cn/open-apis",
            access_token_env="FEISHU_ACCESS_TOKEN",
            app_id_env="FEISHU_APP_ID",
            app_secret_env="FEISHU_APP_SECRET",
            spreadsheet_token="sheet-token",
            sheet_id="default-tab",
            header_row=0,
            first_data_row=1,
            columns={},
            layout="daily_grid",
            monthly_sheet_ids={"2026-11": "november-tab"},
            date_column="A",
            count_column="B",
            material_start_column="C",
            material_end_column="T",
            last_data_row=31,
            include_duration=False,
        )
        self.row = SheetRow(
            values={
                "occurred_at": "2026-11-01T09:00:00+00:00",
                "title": "A paper",
                "url": "https://example.com/paper",
                "duration_minutes": "30",
                "event_id": "new-event",
            },
            category_color="#4F8EF7",
        )

    def test_first_empty_material_slot_is_written_without_touching_count_formula(self):
        matrix = [["2026/11/1", {"type": "formula", "text": "=COUNTA($C1:$T1)"}, "Old material", ""]]
        writer = InspectableDailyGridWriter(self.config, matrix)

        self.assertEqual(writer.append(self.row), "november-tab!D1")
        self.assertEqual(writer.ranges, [("november-tab", "A1:T31")])
        self.assertEqual(len(writer.writes), 1)
        sheet_id, column, row_number, value = writer.writes[0]
        self.assertEqual((sheet_id, column, row_number), ("november-tab", "D", 1))
        self.assertEqual(value["type"], "formula")
        self.assertEqual(value["text"], '=HYPERLINK("https://example.com/paper","A paper")')

    def test_existing_matching_material_is_not_written_again(self):
        matrix = [["2026/11/1", "1", "A paper"]]
        writer = InspectableDailyGridWriter(self.config, matrix)

        self.assertEqual(writer.append(self.row), "november-tab!C1")
        self.assertEqual(writer.writes, [])

    def test_unmapped_month_and_missing_date_fail_before_writes(self):
        writer = InspectableDailyGridWriter(self.config, [["2026/11/1", "0", ""]])
        december = SheetRow(
            values=dict(self.row.values, occurred_at="2026-12-01T09:00:00+00:00"),
            category_color=self.row.category_color,
        )
        with self.assertRaises(FeishuAPIError):
            writer.append(december)
        self.assertEqual(writer.writes, [])

        writer = InspectableDailyGridWriter(self.config, [["2026/11/2", "0", ""]])
        with self.assertRaises(FeishuAPIError):
            writer.append(self.row)
        self.assertEqual(writer.writes, [])

    def test_full_day_fails_without_writing(self):
        matrix = [["2026/11/1", "18"] + ["material-%s" % number for number in range(18)]]
        writer = InspectableDailyGridWriter(self.config, matrix)

        with self.assertRaises(FeishuAPIError):
            writer.append(self.row)
        self.assertEqual(writer.writes, [])

    def test_duration_can_be_opted_into_visible_text(self):
        duration_config = SheetConfig(
            **dict(self.config.__dict__, include_duration=True)
        )
        plain_row = SheetRow(values=dict(self.row.values, url=""), category_color=self.row.category_color)
        writer = InspectableDailyGridWriter(duration_config, [["2026/11/1", "0", ""]])

        writer.append(plain_row)
        self.assertEqual(writer.writes[0], ("november-tab", "C", 1, "A paper · 30m"))
