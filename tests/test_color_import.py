import io
import unittest
from dataclasses import replace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from habit_agent.color_export import _ExportClient, export_workbook
from habit_agent.color_import import read_month
from habit_agent.config import SheetConfig
from habit_agent.feishu import FeishuAPIError


SHEET = SheetConfig(
    enabled=True, layout="daily_grid", provider="feishu_sheets",
    api_base_url="https://open.feishu.cn/open-apis", access_token_env="TEST_TOKEN",
    app_id_env="TEST_ID", app_secret_env="TEST_SECRET", spreadsheet_token="sample",
    sheet_id="example", header_row=0, first_data_row=1, columns={},
)
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def workbook(day="2025-01-01", duplicate=False):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        second = '<sheet name="Copy" r:id="rId2"/>' if duplicate else ""
        archive.writestr("xl/workbook.xml", f"""
          <workbook xmlns="{NS}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets><sheet name="January" r:id="rId1"/>{second}</sheets></workbook>""")
        archive.writestr("xl/_rels/workbook.xml.rels", """
          <Relationships><Relationship Id="rId1" Type="x/worksheet" Target="worksheets/sheet1.xml"/>
          <Relationship Id="rId2" Type="x/worksheet" Target="/xl/worksheets/sheet1.xml"/></Relationships>""")
        archive.writestr("xl/sharedStrings.xml", f"""
          <sst xmlns="{NS}"><si><r><t>Arch</t></r><r><t>ive</t></r></si></sst>""")
        archive.writestr("xl/styles.xml", f"""
          <styleSheet xmlns="{NS}"><fills><fill><patternFill patternType="none"/></fill>
          <fill><patternFill patternType="solid"><fgColor rgb="FFEAC211"/></patternFill></fill>
          <fill><patternFill patternType="solid"><fgColor theme="3"/></patternFill></fill>
          </fills><cellXfs><xf fillId="0"/><xf fillId="1"/><xf fillId="2"/></cellXfs></styleSheet>""")
        archive.writestr("xl/worksheets/sheet1.xml", f"""
          <worksheet xmlns="{NS}"><sheetData><row r="1">
          <c r="A1" t="str" s="1"><v>{day}</v></c><c r="B1" s="1"><v>8</v></c>
          <c r="C1" t="s" s="1"><v>0</v></c>
          <c r="D1" t="inlineStr" s="1"><is><t>森林</t></is></c>
          <c r="E1" t="str" s="2"><v>Theme</v></c><c r="F1" t="str"><v>Uncolored</v></c>
          <c r="G1" t="str" s="1"><v>Conditional</v></c><c r="H1" s="1"/>
          <c r="T1" s="1"><f>HYPERLINK("https://example.org","Title")</f></c>
          <c r="U1" t="str" s="1"><v>Outside</v></c></row></sheetData>
          <conditionalFormatting sqref="$G$1:$G$3 B1:B31"/></worksheet>""")
    data.seek(0)
    return data


class WorkbookTests(unittest.TestCase):
    def test_direct_rgb_only_with_displayed_labels_and_boundaries(self):
        self.assertEqual(read_month(workbook(), SHEET, "2025-01"), [
            ("2025-01-01", "C1", "Archive", "#EAC211"),
            ("2025-01-01", "D1", "森林", "#EAC211"),
            ("2025-01-01", "T1", "Title", "#EAC211"),
        ])

    def test_ambiguous_months_and_day_numbers_require_tab(self):
        for data in (workbook(duplicate=True), workbook(day="1")):
            with self.assertRaises(ValueError):
                read_month(data, SHEET, "2025-01")
            self.assertEqual(len(read_month(data, SHEET, "2025-01", "January")), 3)

    def test_reject_invalid_or_wrong_workbook(self):
        for data in (workbook(day="2025-02-01"), io.BytesIO(b"broken")):
            with self.assertRaises(ValueError):
                read_month(data, SHEET, "2025-01")

    @patch("habit_agent.color_export.time.sleep")
    @patch("habit_agent.color_export.build_opener")
    @patch.object(_ExportClient, "_token", return_value="example")
    @patch.object(_ExportClient, "_request")
    def test_fetch_in_memory_with_pending_then_complete(self, request, token, opener, sleep):
        request.side_effect = [
            {"ticket": "job-1"}, {"result": {"job_status": 2}},
            {"result": {"job_status": 0, "file_token": "file-1"}},
        ]
        response = MagicMock()
        response.read.return_value = workbook().getvalue()
        opener.return_value.open.return_value.__enter__.return_value = response
        data = export_workbook(SHEET)
        self.assertEqual(len(read_month(data, SHEET, "2025-01")), 3)
        self.assertEqual(request.call_args_list[0].args[0:2], ("POST", "/drive/v1/export_tasks"))
        self.assertEqual(request.call_args_list[1].args, ("GET", "/drive/v1/export_tasks/job-1?token=sample"))
        download = opener.return_value.open.call_args.args[0]
        self.assertTrue(download.full_url.endswith("/drive/v1/export_tasks/file/file-1/download"))
        self.assertEqual(download.get_method(), "GET")
        sleep.assert_called_once()

    @patch.object(_ExportClient, "_request", side_effect=FeishuAPIError("private response"))
    def test_disabled_or_failed_remote_source(self, request):
        with self.assertRaises(ValueError):
            export_workbook(replace(SHEET, enabled=False))
        request.assert_not_called()
        with self.assertRaises(RuntimeError) as caught:
            export_workbook(SHEET)
        self.assertNotIn("private response", str(caught.exception))
