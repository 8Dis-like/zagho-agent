"""On-demand, read-only workbook export for personal topic colors."""

from __future__ import annotations

import time
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .color_import import _MAX_ARCHIVE
from .config import SheetConfig
from .feishu import FeishuAPIError, FeishuSheetsWriter


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ExportClient(FeishuSheetsWriter):
    def download(self, file_token: str) -> BytesIO:
        path = "/drive/v1/export_tasks/file/%s/download" % quote(file_token, safe="")
        request = Request(self.sheet.api_base_url.rstrip("/") + path,
                          headers={"Authorization": "Bearer " + self._token()})
        with build_opener(_NoRedirect()).open(request, timeout=30) as response:
            data = response.read(_MAX_ARCHIVE + 1)
        if len(data) > _MAX_ARCHIVE:
            raise ValueError("Workbook exceeds the import size limit")
        return BytesIO(data)

    def export(self) -> BytesIO:
        token = self.sheet.spreadsheet_token
        task = self._request("POST", "/drive/v1/export_tasks",
                             {"file_extension": "xlsx", "token": token, "type": "sheet"})
        ticket = quote(task["ticket"], safe="")
        path = "/drive/v1/export_tasks/%s?%s" % (ticket, urlencode({"token": token}))
        for _ in range(15):
            result = self._request("GET", path)["result"]
            state = result["job_status"]
            if state == 0:
                return self.download(result["file_token"])
            if state not in (1, 2):
                raise FeishuAPIError("Export failed")
            time.sleep(2)
        raise TimeoutError("Workbook export timed out")


def export_workbook(sheet: SheetConfig) -> BytesIO:
    if not sheet.enabled or sheet.layout != "daily_grid":
        raise ValueError("Enable the Feishu daily grid or import a local XLSX file")
    try:
        return _ExportClient(sheet).export()
    except HTTPError as error:
        error.close()
    except (FeishuAPIError, OSError, URLError, ValueError, TypeError, KeyError, AttributeError):
        pass
    # The provider may include private workbook identifiers in error bodies.
    raise RuntimeError("Feishu export unavailable. Check export permission or use an XLSX file.")
