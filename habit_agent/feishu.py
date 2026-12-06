"""Feishu Sheets adapters for event logs and daily material grids.

Each adapter writes only its owned cells, never a broad rectangular range.
That avoids accidentally clearing formulas or personal columns in an existing
sheet.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timedelta, tzinfo
from itertools import zip_longest
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from .adapters import SheetRow
from .config import SheetConfig
from .domain import LprmCell, lprm_content_hash


class FeishuAPIError(RuntimeError):
    pass


def column_number(column: str) -> int:
    """Convert Excel-style column label to a one-indexed integer."""

    result = 0
    for char in column.upper().strip():
        if not "A" <= char <= "Z":
            raise ValueError("Invalid sheet column: %s" % column)
        result = result * 26 + (ord(char) - ord("A") + 1)
    if not result:
        raise ValueError("Sheet column cannot be empty")
    return result


def column_label(number: int) -> str:
    """Convert a one-indexed column number to an Excel-style label."""

    if number < 1:
        raise ValueError("Sheet column number must be positive")
    letters = []
    while number:
        number, remainder = divmod(number - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters))


def _cell_text(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("text", value.get("value", ""))).strip()
    if isinstance(value, list):
        # The Sheets API returns rich-text cells as a list of small spans, for
        # example ``[{"text": "label", "link": "https://…"}]``.  Preserve
        # the visible label without serialising Python's list representation
        # into the private ledger.
        return "".join(_cell_text(part) for part in value).strip()
    return str(value or "").strip()


_DATE_RE = re.compile(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})")
_SERIAL_DATE_RE = re.compile(r"^\s*(?P<serial>\d+)(?:\.\d+)?\s*$")
_HYPERLINK_RE = re.compile(
    r'^\s*=\s*HYPERLINK\("(?P<url>(?:[^"]|"")*)"\s*,\s*"(?P<label>(?:[^"]|"")*)"\)\s*$',
    re.IGNORECASE,
)
_FEISHU_DATE_EPOCH = date(1899, 12, 30)


def _month_start_for_sheet(sheet: SheetConfig, sheet_id: str) -> Optional[date]:
    """Return the configured month for a daily-grid tab, if it has one."""

    for month_key, configured_sheet_id in sheet.monthly_sheet_ids.items():
        if str(configured_sheet_id) != str(sheet_id):
            continue
        try:
            return date.fromisoformat("%s-01" % month_key)
        except ValueError:
            return None
    return None


def _parse_daily_grid_date(value: Any, *, fallback_month: Optional[date] = None) -> Optional[date]:
    """Interpret a Feishu calendar cell without guessing from material text.

    The Sheets value API often exposes a formatted LPRM date as its numeric
    spreadsheet serial (for example, ``46327`` is 2026-11-01).  Month-scoped
    tabs can also contain a plain day number such as ``1``.
    """

    text = _cell_text(value)
    candidate = _DATE_RE.search(text)
    if candidate:
        try:
            return date(*(int(part) for part in candidate.groups()))
        except ValueError:
            return None

    serial_match = _SERIAL_DATE_RE.match(text)
    if not serial_match:
        return None
    serial = int(serial_match.group("serial"))
    if fallback_month is not None and 1 <= serial <= 31:
        try:
            return date(fallback_month.year, fallback_month.month, serial)
        except ValueError:
            return None
    try:
        # The 1900 spreadsheet calendar convention includes Excel's historic
        # leap-year adjustment, so this epoch maps 46327 to 2026-11-01.
        return _FEISHU_DATE_EPOCH + timedelta(days=serial)
    except OverflowError:
        return None


def _formula_string(value: str) -> str:
    """Escape a string literal embedded in a Sheets formula."""

    return value.replace('"', '""')


def _http_url(value: str) -> Optional[str]:
    """Return only ordinary web URLs, so a title cannot inject a formula."""

    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return value
    return None


class FeishuSheetsWriter:
    """Append sheet rows through Feishu's server-side Sheets API.

    An app/user access token must have permission to edit the target document.
    For a self-built app, share the sheet with the application or grant it the
    matching document scope before enabling sync.
    """

    def __init__(
        self,
        sheet: SheetConfig,
        *,
        environ: Optional[Mapping[str, str]] = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        if sheet.provider != "feishu_sheets":
            raise ValueError("Unsupported sheet provider: %s" % sheet.provider)
        self.sheet = sheet
        self.destination = "feishu_sheets:%s:%s" % (sheet.spreadsheet_token, sheet.sheet_id)
        self._environ = environ if environ is not None else os.environ
        self._now = now
        self._cached_token: Optional[Tuple[str, float]] = None

    def append(self, row: SheetRow) -> str:
        event_id = row.values.get("event_id", "")
        if not event_id:
            raise ValueError("event_id is required for safe sheet syncing")

        existing_row = self._find_existing_event(event_id)
        if existing_row is not None:
            return "%s!%s" % (self.sheet.sheet_id, existing_row)

        target_row = self._next_free_row()
        # Event ID goes last: an interrupted attempt will overwrite harmlessly
        # on retry until every activity field has been written.
        keys = [key for key in row.values if key != "event_id"] + ["event_id"]
        for key in keys:
            column = self.sheet.columns.get(key)
            if not column:
                continue
            self._put_cell(column, target_row, row.values[key])
        # Cell styling intentionally stays out of this first writer.  Existing
        # conditional-format rules can use the Category column and preserve the
        # user's colors; precise direct styling is added after sheet inspection.
        return "%s!%s" % (self.sheet.sheet_id, target_row)

    def _find_existing_event(self, event_id: str) -> Optional[int]:
        event_column = self.sheet.columns["event_id"]
        values = self._get_column(event_column)
        for offset, value in enumerate(values):
            if _cell_text(value) == event_id:
                return self.sheet.first_data_row + offset
        return None

    def _next_free_row(self) -> int:
        # The title column is a safe anchor for historical rows which predate
        # this agent and therefore do not yet have event IDs.
        title_values = self._get_column(self.sheet.columns["title"])
        event_values = self._get_column(self.sheet.columns["event_id"])
        occupied = [
            index
            for index, values in enumerate(zip_longest(title_values, event_values, fillvalue=""))
            if any(_cell_text(value) for value in values)
        ]
        return self.sheet.first_data_row + (max(occupied) + 1 if occupied else 0)

    def _get_column(self, column: str) -> List[Any]:
        range_ref = "%s!%s%s:%s" % (
            self.sheet.sheet_id,
            column,
            self.sheet.first_data_row,
            column,
        )
        encoded_range = quote(range_ref, safe="!")
        payload = self._request("GET", "/sheets/v2/spreadsheets/%s/values/%s" % (self.sheet.spreadsheet_token, encoded_range))
        value_range = payload.get("valueRange", payload.get("value_range", {}))
        values = value_range.get("values", [])
        return [item[0] if isinstance(item, list) and item else "" for item in values]

    def _put_cell(self, column: str, row_number: int, value: str) -> None:
        range_ref = "%s!%s%s:%s%s" % (self.sheet.sheet_id, column, row_number, column, row_number)
        self._request(
            "PUT",
            "/sheets/v2/spreadsheets/%s/values" % self.sheet.spreadsheet_token,
            {"valueRange": {"range": range_ref, "values": [[value]]}},
        )

    def _token(self) -> str:
        direct_token = self._environ.get(self.sheet.access_token_env)
        if direct_token:
            return direct_token
        if self._cached_token and self._cached_token[1] > self._now():
            return self._cached_token[0]
        app_id = self._environ.get(self.sheet.app_id_env)
        app_secret = self._environ.get(self.sheet.app_secret_env)
        if not app_id or not app_secret:
            raise FeishuAPIError(
                "Set %s, or both %s and %s, before syncing Feishu."
                % (self.sheet.access_token_env, self.sheet.app_id_env, self.sheet.app_secret_env)
            )
        # Feishu's current self-built-app flow is OAuth 2.0 client
        # credentials.  ``access_token`` is the tenant access token under its
        # new name; it is deliberately not persisted and is refreshed from the
        # app credentials as needed.  A direct FEISHU_ACCESS_TOKEN remains
        # useful for short-lived manual troubleshooting.
        result = self._oauth_request(
            {
                "grant_type": "client_credentials",
                "client_id": app_id,
                "client_secret": app_secret,
            }
        )
        # Keep the legacy response name as a small compatibility affordance
        # for a self-hosted mock or an older Feishu environment.  The current
        # public endpoint returns ``access_token``.
        token = result.get("access_token") or result.get("tenant_access_token")
        if not token:
            raise FeishuAPIError("Feishu did not return an access token")
        expires_in = int(result.get("expires_in", result.get("expire", 7200)))
        self._cached_token = (str(token), self._now() + max(expires_in - 60, 60))
        return str(token)

    def _oauth_request(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """Get an app token from Feishu's OAuth endpoint.

        This endpoint deliberately has a different response envelope from the
        regular OpenAPI endpoints: ``access_token`` and ``expires_in`` live at
        the top level rather than inside ``data``.  Keep it separate so sheet
        calls can retain their ordinary ``{code, msg, data}`` handling.
        """

        request = Request(
            "https://accounts.feishu.cn/oauth/v3/token",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        try:
            with urlopen(request, timeout=15) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as error:
            details = error.read().decode("utf-8", errors="replace")
            raise FeishuAPIError("Feishu OAuth HTTP %s: %s" % (error.code, details)) from error
        except URLError as error:
            raise FeishuAPIError("Could not reach Feishu OAuth: %s" % error.reason) from error

        try:
            decoded = json.loads(response_body)
        except json.JSONDecodeError as error:
            raise FeishuAPIError("Feishu OAuth returned invalid JSON") from error
        if decoded.get("code", 0) != 0:
            message = decoded.get("error_description", decoded.get("msg", ""))
            raise FeishuAPIError("Feishu OAuth error %s: %s" % (decoded.get("code"), message))
        return decoded

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Mapping[str, Any]] = None,
        *,
        include_auth: bool = True,
    ) -> Dict[str, Any]:
        url = self.sheet.api_base_url.rstrip("/") + path
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if include_auth:
            headers["Authorization"] = "Bearer " + self._token()
        request = Request(url, data=body, method=method, headers=headers)
        try:
            with urlopen(request, timeout=15) as response:
                response_body = response.read().decode("utf-8")
        except HTTPError as error:
            details = error.read().decode("utf-8", errors="replace")
            raise FeishuAPIError("Feishu HTTP %s: %s" % (error.code, details)) from error
        except URLError as error:
            raise FeishuAPIError("Could not reach Feishu: %s" % error.reason) from error

        try:
            decoded = json.loads(response_body)
        except json.JSONDecodeError as error:
            raise FeishuAPIError("Feishu returned invalid JSON") from error
        if decoded.get("code", 0) != 0:
            raise FeishuAPIError("Feishu error %s: %s" % (decoded.get("code"), decoded.get("msg", "")))
        return decoded.get("data", {})


class FeishuDailyGridWriter(FeishuSheetsWriter):
    """Write one material into a pre-existing day-per-row journal.

    The LPRM-style layout deliberately remains under the user's control:
    the date lives in column A, a count formula and its conditional formatting
    live in B, and C:T are material slots.  This writer reads the existing day
    row and writes exactly one vacant material cell.  It never replaces the
    date, count formula, or any cell formatting.
    """

    def __init__(
        self,
        sheet: SheetConfig,
        *,
        timezone: Optional[tzinfo] = None,
        environ: Optional[Mapping[str, str]] = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        if sheet.layout != "daily_grid":
            raise ValueError("FeishuDailyGridWriter requires sheet.layout=daily_grid")
        super().__init__(sheet, environ=environ, now=now)
        if column_number(sheet.material_start_column) > column_number(sheet.material_end_column):
            raise ValueError("daily_grid.material_start_column must be before material_end_column")
        self.destination = "feishu_daily_grid:%s" % sheet.spreadsheet_token
        self._timezone = timezone

    def append(self, row: SheetRow) -> str:
        if not row.values.get("event_id"):
            raise ValueError("event_id is required for safe sheet syncing")
        activity_day = self._activity_day(row)
        sheet_id = self._sheet_for_day(activity_day)
        matrix, first_column = self._get_daily_grid(sheet_id)
        target_row = self._find_day_row(matrix, first_column, activity_day, sheet_id)
        display = self._display_text(row)
        target_column, already_present = self._material_slot(
            matrix,
            first_column,
            target_row,
            display,
            sheet_id,
        )
        if target_column is None:
            raise FeishuAPIError(
                "No empty material slot in %s!%s%s:%s%s for %s"
                % (
                    sheet_id,
                    self.sheet.material_start_column,
                    target_row,
                    self.sheet.material_end_column,
                    target_row,
                    activity_day.isoformat(),
                )
            )
        if already_present:
            return self._lprm_reference(sheet_id, target_column, target_row)
        self._put_value(sheet_id, target_column, target_row, self._display_value(row, display))
        return self._lprm_reference(sheet_id, target_column, target_row)

    def expected_lprm_content_hash(self, row: SheetRow, remote_reference: str) -> str:
        """Return the exact fingerprint a later LPRM scan should observe.

        The ledger uses this to distinguish a legitimate later agent write into
        a reused blank slot from a manual edit of an older agent-owned cell.
        ``remote_reference`` is accepted so other writer implementations can
        share the same optional interface.
        """

        del remote_reference
        activity_day = self._activity_day(row)
        return lprm_content_hash(
            activity_day.isoformat(),
            self._display_text(row),
            _http_url(str(row.values.get("url", ""))),
        )

    def _lprm_reference(self, sheet_id: str, column: str, row_number: int) -> str:
        """Namespace an LPRM cell receipt by workbook as well as tab/cell."""

        return "%s:%s!%s%s" % (self.sheet.spreadsheet_token, sheet_id, column, row_number)

    def preview(self, row: SheetRow) -> Dict[str, Any]:
        """Describe an offline sync without guessing which slot is empty."""

        activity_day = self._activity_day(row)
        sheet_id = self._sheet_for_day(activity_day)
        return {
            "layout": "daily_grid",
            "sheet_id": sheet_id,
            "date": activity_day.isoformat(),
            "target": "first empty cell in %s:%s" % (
                self.sheet.material_start_column,
                self.sheet.material_end_column,
            ),
            "text": self._display_text(row),
            "has_hyperlink": bool(_http_url(str(row.values.get("url", "")))),
        }

    def _activity_day(self, row: SheetRow) -> date:
        raw = str(row.values.get("occurred_at", ""))
        try:
            occurred_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("Sheet row has an invalid occurred_at timestamp") from error
        if occurred_at.tzinfo is not None and self._timezone is not None:
            occurred_at = occurred_at.astimezone(self._timezone)
        return occurred_at.date()

    def _sheet_for_day(self, activity_day: date) -> str:
        month_key = activity_day.strftime("%Y-%m")
        if self.sheet.monthly_sheet_ids:
            try:
                return self.sheet.monthly_sheet_ids[month_key]
            except KeyError as error:
                raise FeishuAPIError(
                    "No daily-grid sheet ID is configured for %s; add it to sheet.daily_grid.monthly_sheet_ids."
                    % month_key
                ) from error
        return self.sheet.sheet_id

    def _get_daily_grid(self, sheet_id: str) -> Tuple[List[List[Any]], int]:
        first_column = min(
            column_number(self.sheet.date_column),
            column_number(self.sheet.material_start_column),
            column_number(self.sheet.material_end_column),
        )
        last_column = max(
            column_number(self.sheet.date_column),
            column_number(self.sheet.material_start_column),
            column_number(self.sheet.material_end_column),
        )
        range_ref = "%s%s:%s%s" % (
            column_label(first_column),
            self.sheet.first_data_row,
            column_label(last_column),
            self.sheet.last_data_row,
        )
        return self._get_range(sheet_id, range_ref), first_column

    def _get_range(self, sheet_id: str, range_ref: str) -> List[List[Any]]:
        encoded_range = quote("%s!%s" % (sheet_id, range_ref), safe="!")
        payload = self._request(
            "GET",
            "/sheets/v2/spreadsheets/%s/values/%s" % (self.sheet.spreadsheet_token, encoded_range),
        )
        value_range = payload.get("valueRange", payload.get("value_range", {}))
        raw_values = value_range.get("values", [])
        if not isinstance(raw_values, list):
            raise FeishuAPIError("Feishu returned an invalid sheet value range")
        return [list(value) if isinstance(value, list) else [] for value in raw_values]

    def _find_day_row(
        self,
        matrix: List[List[Any]],
        first_column: int,
        activity_day: date,
        sheet_id: str,
    ) -> int:
        date_index = column_number(self.sheet.date_column) - first_column
        fallback_month = _month_start_for_sheet(self.sheet, sheet_id)
        for offset, values in enumerate(matrix):
            if date_index >= len(values):
                continue
            value_day = _parse_daily_grid_date(
                values[date_index], fallback_month=fallback_month
            )
            if value_day == activity_day:
                return self.sheet.first_data_row + offset
        raise FeishuAPIError(
            "Could not find the date %s in %s%s:%s%s. The writer made no changes."
            % (
                activity_day.isoformat(),
                sheet_id,
                self.sheet.date_column,
                self.sheet.date_column,
                self.sheet.last_data_row,
            )
        )

    def _material_slot(
        self,
        matrix: List[List[Any]],
        first_column: int,
        target_row: int,
        display: str,
        sheet_id: str,
    ) -> Tuple[Optional[str], bool]:
        row_index = target_row - self.sheet.first_data_row
        values = matrix[row_index] if row_index < len(matrix) else []
        start = column_number(self.sheet.material_start_column)
        end = column_number(self.sheet.material_end_column)
        first_empty: Optional[str] = None
        for number in range(start, end + 1):
            column = column_label(number)
            index = number - first_column
            existing = _cell_text(values[index]) if index < len(values) else ""
            # This modest content check makes a retry after a remote success
            # less likely to duplicate an entry before SQLite records it.
            if existing == display:
                return column, True
            if not existing and first_empty is None:
                first_empty = column
        return first_empty, False

    def _display_text(self, row: SheetRow) -> str:
        title = str(row.values.get("title", "")).strip()
        if not title:
            raise ValueError("title is required for daily-grid syncing")
        if not self.sheet.include_duration:
            return title
        duration = str(row.values.get("duration_minutes", "")).strip()
        return "%s · %sm" % (title, duration) if duration else title

    def _display_value(self, row: SheetRow, display: str) -> Any:
        url = _http_url(str(row.values.get("url", "")).strip())
        if not url:
            return display
        return {
            "type": "formula",
            "text": '=HYPERLINK("%s","%s")' % (_formula_string(url), _formula_string(display)),
        }

    def _put_value(self, sheet_id: str, column: str, row_number: int, value: Any) -> None:
        range_ref = "%s!%s%s:%s%s" % (sheet_id, column, row_number, column, row_number)
        self._request(
            "PUT",
            "/sheets/v2/spreadsheets/%s/values" % self.sheet.spreadsheet_token,
            {"valueRange": {"range": range_ref, "values": [[value]]}},
        )


class FeishuLprmReader(FeishuSheetsWriter):
    """Read non-empty LPRM material cells without modifying the workbook.

    A Sheets edit event is only a wake-up signal; this reader reconciles the
    configured daily-grid range to find the actual cell-level changes.
    """

    def __init__(
        self,
        sheet: SheetConfig,
        *,
        environ: Optional[Mapping[str, str]] = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        if sheet.layout != "daily_grid":
            raise ValueError("FeishuLprmReader requires sheet.layout=daily_grid")
        super().__init__(sheet, environ=environ, now=now)
        if column_number(sheet.material_start_column) > column_number(sheet.material_end_column):
            raise ValueError("daily_grid.material_start_column must be before material_end_column")
        self.destination = "feishu_daily_grid:%s" % sheet.spreadsheet_token

    @property
    def file_token(self) -> str:
        return self.sheet.spreadsheet_token

    def scan(self) -> Dict[str, Tuple[LprmCell, ...]]:
        """Return a full snapshot of every explicitly configured LPRM tab."""

        return {sheet_id: tuple(self._scan_sheet(sheet_id)) for sheet_id in self._sheet_ids()}

    def source_for_sheet(self, sheet_id: str) -> str:
        return "feishu_lprm:%s:%s" % (self.sheet.spreadsheet_token, sheet_id)

    def subscribe_to_edit_events(self) -> Dict[str, Any]:
        """Subscribe this app identity to edits of the configured workbook."""

        return self._request(
            "POST",
            "/drive/v1/files/%s/subscribe?file_type=sheet"
            % quote(self.sheet.spreadsheet_token, safe=""),
            {},
        )

    def edit_event_subscription(self) -> Dict[str, Any]:
        """Read the current workbook event-subscription state."""

        return self._request(
            "GET",
            "/drive/v1/files/%s/get_subscribe?file_type=sheet"
            % quote(self.sheet.spreadsheet_token, safe=""),
        )

    def _sheet_ids(self) -> Tuple[str, ...]:
        candidates = self.sheet.monthly_sheet_ids.values() or (self.sheet.sheet_id,)
        return tuple(dict.fromkeys(str(value) for value in candidates if str(value)))

    def _scan_sheet(self, sheet_id: str) -> List[LprmCell]:
        matrix, first_column = self._get_daily_grid(sheet_id)
        date_index = column_number(self.sheet.date_column) - first_column
        start = column_number(self.sheet.material_start_column)
        end = column_number(self.sheet.material_end_column)
        fallback_month = _month_start_for_sheet(self.sheet, sheet_id)
        cells: List[LprmCell] = []
        for row_offset, values in enumerate(matrix):
            if date_index >= len(values):
                continue
            local_date = self._parse_date(
                values[date_index], fallback_month=fallback_month
            )
            if local_date is None:
                continue
            row_number = self.sheet.first_data_row + row_offset
            for column_number_value in range(start, end + 1):
                value_index = column_number_value - first_column
                value = values[value_index] if value_index < len(values) else ""
                display_text, url = self._material_content(value)
                if not display_text:
                    continue
                cell = "%s%s" % (column_label(column_number_value), row_number)
                content_hash = lprm_content_hash(local_date.isoformat(), display_text, url)
                cells.append(
                    LprmCell(
                        source_key="%s:%s!%s" % (self.sheet.spreadsheet_token, sheet_id, cell),
                        sheet_id=sheet_id,
                        cell=cell,
                        local_date=local_date.isoformat(),
                        display_text=display_text,
                        url=url,
                        content_hash=content_hash,
                    )
                )
        return cells

    def _get_daily_grid(self, sheet_id: str) -> Tuple[List[List[Any]], int]:
        first_column = min(
            column_number(self.sheet.date_column),
            column_number(self.sheet.material_start_column),
            column_number(self.sheet.material_end_column),
        )
        last_column = max(
            column_number(self.sheet.date_column),
            column_number(self.sheet.material_start_column),
            column_number(self.sheet.material_end_column),
        )
        range_ref = "%s%s:%s%s" % (
            column_label(first_column),
            self.sheet.first_data_row,
            column_label(last_column),
            self.sheet.last_data_row,
        )
        encoded_range = quote("%s!%s" % (sheet_id, range_ref), safe="!")
        payload = self._request(
            "GET",
            "/sheets/v2/spreadsheets/%s/values/%s" % (self.sheet.spreadsheet_token, encoded_range),
        )
        value_range = payload.get("valueRange", payload.get("value_range", {}))
        raw_values = value_range.get("values", [])
        if not isinstance(raw_values, list):
            raise FeishuAPIError("Feishu returned an invalid sheet value range")
        return [list(value) if isinstance(value, list) else [] for value in raw_values], first_column

    @staticmethod
    def _parse_date(value: Any, *, fallback_month: Optional[date] = None) -> Optional[date]:
        return _parse_daily_grid_date(value, fallback_month=fallback_month)

    @staticmethod
    def _material_content(value: Any) -> Tuple[str, Optional[str]]:
        text = _cell_text(value)
        url: Optional[str] = None
        if isinstance(value, dict):
            candidate_url = value.get("url", value.get("link", ""))
            url = _http_url(str(candidate_url)) if candidate_url else None
        elif isinstance(value, list):
            # Rich-text ranges return a sequence of spans.  A material slot is
            # usually one span, but combining labels and accepting the first
            # ordinary HTTP(S) target also handles an edited multi-span cell.
            for part in value:
                if not isinstance(part, dict):
                    continue
                candidate_url = part.get("url", part.get("link", ""))
                candidate = _http_url(str(candidate_url)) if candidate_url else None
                if candidate:
                    url = candidate
                    break
        match = _HYPERLINK_RE.match(text)
        if match:
            raw_url = match.group("url").replace('""', '"')
            raw_label = match.group("label").replace('""', '"')
            return raw_label.strip(), _http_url(raw_url)
        return text, url


class DryRunSheetWriter:
    """A local writer for safely previewing what a sync would send."""

    destination = "dry_run"

    def __init__(self) -> None:
        self.rows: List[SheetRow] = []

    def append(self, row: SheetRow) -> str:
        self.rows.append(row)
        return "dry-run:%s" % row.values["event_id"]
