import json
from dataclasses import replace
from datetime import timezone
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from habit_agent.adapters import SheetRow
from habit_agent.config import SheetConfig
from habit_agent.feishu import (
    FeishuAPIError,
    FeishuDailyGridWriter,
    FeishuLprmReader,
    FeishuSheetsWriter,
    column_label,
    column_number,
)
from habit_agent.domain import lprm_content_hash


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

    def _request_app_token(self, url, payload):
        self.requests.append((url, payload))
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


class InspectableLprmReader(FeishuLprmReader):
    def __init__(self, config, matrices):
        super().__init__(config, environ={"FEISHU_ACCESS_TOKEN": "token"})
        self.matrices = matrices

    def _get_daily_grid(self, sheet_id):
        return self.matrices[sheet_id], 1


class SubscriptionInspectableLprmReader(FeishuLprmReader):
    def __init__(self, config):
        super().__init__(config, environ={"FEISHU_ACCESS_TOKEN": "token"})
        self.requests = []

    def _request(self, method, path, payload=None, **kwargs):
        self.requests.append((method, path, payload))
        return {}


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
                ("https://accounts.feishu.cn/oauth/v3/token", {
                    "grant_type": "client_credentials",
                    "client_id": "cli_example",
                    "client_secret": "secret-example",
                })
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

    def test_internal_app_renews_token_before_expiry_on_the_same_host(self):
        now = 1000
        writer = FeishuSheetsWriter(
            replace(self.config, app_token_flow="tenant_internal"),
            environ={"FEISHU_APP_ID": "cli_example", "FEISHU_APP_SECRET": "test-secret"},
            now=lambda: now,
        )
        responses = [
            BytesIO(b'{"code":0,"tenant_access_token":"token-1","expire":7200}'),
            BytesIO(b'{"code":0,"data":{}}'),
            BytesIO(b'{"code":0,"tenant_access_token":"token-2","expire":7200}'),
            BytesIO(b'{"code":0,"data":{}}'),
        ]
        with patch("habit_agent.feishu.urlopen", side_effect=responses) as send:
            self.assertEqual(writer._token(), "token-1")
            now = 8139
            writer._request("GET", "/test")
            now = 8140
            writer._request("GET", "/test")

        initial, read1, renewal, read2 = [call.args[0] for call in send.call_args_list]
        for exchange in (initial, renewal):
            self.assertEqual(exchange.full_url, "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal")
            self.assertEqual(exchange.method, "POST")
            self.assertEqual(json.loads(exchange.data), {"app_id": "cli_example", "app_secret": "test-secret"})
            self.assertIsNone(exchange.get_header("Authorization"))
        for read, token in ((read1, "token-1"), (read2, "token-2")):
            self.assertEqual(read.full_url, "https://open.feishu.cn/open-apis/test")
            self.assertEqual(read.get_header("Authorization"), "Bearer " + token)
            self.assertIsNone(read.data)

    def test_internal_app_authentication_errors_hide_response_bodies(self):
        writer = FeishuSheetsWriter(
            replace(self.config, app_token_flow="tenant_internal"),
            environ={"FEISHU_APP_ID": "cli_example", "FEISHU_APP_SECRET": "test-secret"},
        )
        for response in (
            HTTPError("https://open.feishu.cn", 401, "bad credentials", {}, BytesIO(b"test-secret")),
            BytesIO(b'{"code":10001,"msg":"test-secret"}'),
        ):
            with patch("habit_agent.feishu.urlopen", side_effect=[response]):
                with self.assertRaises(FeishuAPIError) as result:
                    writer._token()
            self.assertNotIn("test-secret", str(result.exception))
            self.assertIsNone(writer._cached_token)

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

        self.assertEqual(writer.append(self.row), "sheet-token:november-tab!D1")
        self.assertEqual(writer.ranges, [("november-tab", "A1:T31")])
        self.assertEqual(len(writer.writes), 1)
        sheet_id, column, row_number, value = writer.writes[0]
        self.assertEqual((sheet_id, column, row_number), ("november-tab", "D", 1))
        self.assertEqual(value["type"], "formula")
        self.assertEqual(value["text"], '=HYPERLINK("https://example.com/paper","A paper")')

    def test_existing_matching_material_is_not_written_again(self):
        matrix = [["2026/11/1", "1", "A paper"]]
        writer = InspectableDailyGridWriter(self.config, matrix)

        self.assertEqual(writer.append(self.row), "sheet-token:november-tab!C1")
        self.assertEqual(writer.writes, [])

    def test_feishu_numeric_date_serial_finds_the_daily_row(self):
        # Feishu returns 2026-11-01 as this spreadsheet serial in LPRM.
        writer = InspectableDailyGridWriter(self.config, [["46327", "0", ""]])

        self.assertEqual(writer.append(self.row), "sheet-token:november-tab!C1")
        self.assertEqual(writer.writes[0][:3], ("november-tab", "C", 1))

    def test_month_scoped_day_number_finds_the_daily_row(self):
        writer = InspectableDailyGridWriter(self.config, [["1", "0", ""]])

        self.assertEqual(writer.append(self.row), "sheet-token:november-tab!C1")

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

    def test_expected_agent_hash_matches_the_written_lprm_formula(self):
        writer = InspectableDailyGridWriter(self.config, [["2026/11/1", "0", ""]])

        remote_reference = writer.append(self.row)
        formula = writer.writes[0][3]
        display_text, url = FeishuLprmReader._material_content(formula)

        self.assertEqual(
            writer.expected_lprm_content_hash(self.row, remote_reference),
            lprm_content_hash("2026-11-01", display_text, url),
        )


class FeishuLprmReaderTests(TestCase):
    def test_reader_extracts_material_cells_without_writing(self):
        config = SheetConfig(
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
        )
        reader = InspectableLprmReader(
            config,
            {
                "november-tab": [
                    [
                        "2026/11/1",
                        "2",
                        {"type": "formula", "text": '=HYPERLINK("https://example.com/paper","A paper")'},
                        "A video",
                    ]
                ]
            },
        )

        snapshot = reader.scan()["november-tab"]

        self.assertEqual(
            [(cell.cell, cell.display_text) for cell in snapshot],
            [("C1", "A paper"), ("D1", "A video")],
        )
        self.assertEqual(snapshot[0].url, "https://example.com/paper")
        self.assertEqual(snapshot[0].local_date, "2026-11-01")
        self.assertEqual(snapshot[0].source_key, "sheet-token:november-tab!C1")
        self.assertEqual(reader.destination, "feishu_daily_grid:sheet-token")

    def test_reader_interprets_feishu_numeric_date_serials(self):
        config = SheetConfig(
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
        )
        reader = InspectableLprmReader(
            config,
            {"november-tab": [["46327", "1", "A paper"]]},
        )

        snapshot = reader.scan()["november-tab"]

        self.assertEqual(len(snapshot), 1)
        self.assertEqual(snapshot[0].local_date, "2026-11-01")

    def test_reader_extracts_link_from_feishu_rich_text_spans(self):
        config = SheetConfig(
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
        )
        reader = InspectableLprmReader(
            config,
            {
                "november-tab": [
                    [
                        "2026/11/1",
                        "1",
                        [
                            {
                                "type": "url",
                                "text": "A linked paper",
                                "link": "https://example.com/paper",
                                "cellPosition": "C1",
                            }
                        ],
                    ]
                ]
            },
        )

        snapshot = reader.scan()["november-tab"]

        self.assertEqual(snapshot[0].display_text, "A linked paper")
        self.assertEqual(snapshot[0].url, "https://example.com/paper")

    def test_malformed_rich_text_link_does_not_break_a_sheet_scan(self):
        text, url = FeishuLprmReader._material_content(
            [{"type": "url", "text": "A title", "link": "https://bad：example"}]
        )

        self.assertEqual(text, "A title")
        self.assertIsNone(url)

    def test_reader_uses_the_document_subscription_endpoints(self):
        config = SheetConfig(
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
        )
        reader = SubscriptionInspectableLprmReader(config)

        reader.subscribe_to_edit_events()
        reader.edit_event_subscription()

        self.assertEqual(
            reader.requests,
            [
                ("POST", "/drive/v1/files/sheet-token/subscribe?file_type=sheet", {}),
                ("GET", "/drive/v1/files/sheet-token/get_subscribe?file_type=sheet", None),
            ],
        )
