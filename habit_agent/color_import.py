"""Read explicit material-cell fills from a local Feishu XLSX export."""

from __future__ import annotations

import re
from contextlib import nullcontext
from datetime import date
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Optional, Union
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .config import SheetConfig
from .feishu import _HYPERLINK_RE, _parse_daily_grid_date, column_number


_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")
_MAX_ARCHIVE = 32 * 1024 * 1024
_MAX_PART = 8 * 1024 * 1024


class _WorkbookXML(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("Workbook XML cannot contain document type declarations")


def _xml(archive, path):
    if archive.getinfo(path).file_size > _MAX_PART:
        raise ValueError("Workbook XML part exceeds the size limit")
    return ET.fromstring(archive.read(path), ET.XMLParser(target=_WorkbookXML()))


def _index(values, raw):
    if raw and re.fullmatch(r"[0-9]{1,8}", raw):
        index = int(raw)
        if index < len(values):
            return values[index]
    return None


def _style_colors(archive):
    if "xl/styles.xml" not in archive.namelist():
        return []
    styles = _xml(archive, "xl/styles.xml")
    fills = []
    for fill in styles.findall(f"{_NS}fills/{_NS}fill"):
        fg = fill.find(f"{_NS}patternFill[@patternType='solid']/{_NS}fgColor")
        color = None
        if fg is not None and set(fg.attrib) <= {"rgb", "tint"}:
            rgb = fg.get("rgb", "")
            if re.fullmatch(r"(?:[0-9A-Fa-f]{2})?[0-9A-Fa-f]{6}", rgb) and float(fg.get("tint", "0")) == 0:
                color = "#" + rgb[-6:].upper()
        fills.append(color)
    return [
        _index(fills, style.get("fillId")) if style.get("applyFill", "1") not in {"0", "false"} else None
        for style in styles.findall(f"{_NS}cellXfs/{_NS}xf")
    ]


def _rich_text(node):
    if node is None:
        return ""
    # Reading only the directly displayed runs excludes phonetic annotations.
    return "".join(part.text or "" for part in node.findall(f"{_NS}t") + node.findall(f"{_NS}r/{_NS}t")).strip()


def _cell_value(cell, strings):
    value = cell.findtext(f"{_NS}v", "").strip()
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        return _rich_text(cell.find(f"{_NS}is"))
    if kind == "s":
        return _index(strings, value) or ""
    if kind in {"str", "d"} and value:
        return value
    formula = cell.find(f"{_NS}f")
    if formula is not None:
        # Read a literal hyperlink label without evaluating arbitrary formulas.
        match = _HYPERLINK_RE.fullmatch("=" + (formula.text or "").lstrip("="))
        if match:
            return match.group("label").replace('""', '"').strip()
    return value if kind == "n" else ""


def _ranges(worksheet):
    """Bounds of conditional formats, whose displayed fill could mask a static one."""
    bounds = []
    for rule in worksheet.iter():
        if rule.tag.rsplit("}", 1)[-1] != "conditionalFormatting":
            continue
        refs = rule.get("sqref") or rule.findtext("{*}sqref", "")
        if not refs:
            raise ValueError("Unsupported conditional-format range")
        for ref in refs.replace("$", "").split():
            start, _, end = ref.partition(":")
            # Excel normally writes whole rows and columns using full cell bounds.
            if start.isalpha() and end.isalpha():
                start, end = start + "1", end + "1048576"
            elif start.isdecimal() and end.isdecimal():
                start, end = "A" + start, "XFD" + end
            first, last = _CELL.fullmatch(start), _CELL.fullmatch(end or start)
            if not first or not last or len(bounds) >= 1024:
                raise ValueError("Unsupported conditional-format range")
            bounds.append((column_number(first[1]), int(first[2]), column_number(last[1]), int(last[2])))
    return bounds


def _sheet_rows(worksheet, sheet, month_start, day_only, strings, colors):
    start = max(3, column_number(sheet.material_start_column))
    end = min(20, column_number(sheet.material_end_column))
    date_col = sheet.date_column.upper().strip()
    count_col = sheet.count_column.upper().strip()
    conditional = _ranges(worksheet)
    found_date = False
    output = []
    for row in worksheet.findall(f"{_NS}sheetData/{_NS}row"):
        day = None
        material = []
        for cell in row.findall(f"{_NS}c"):
            address = cell.get("r", "")
            pos = _CELL.fullmatch(address)
            if not pos:
                continue
            col, row_num = pos[1], int(pos[2])
            if not sheet.first_data_row <= row_num <= sheet.last_data_row:
                continue
            if row.get("r", pos[2]) != pos[2]:
                raise ValueError("Workbook cell address conflicts with its row")
            if col == date_col:
                value = _cell_value(cell, strings)
                if len(value) > 64:
                    continue
                if not day_only and re.fullmatch(r"0*(?:[1-9]|[12][0-9]|3[01])(?:\.0+)?", value):
                    continue
                day = _parse_daily_grid_date(value, fallback_month=month_start if day_only else None)
                continue
            number = column_number(col)
            if col == count_col or not start <= number <= end:
                continue
            color = _index(colors, cell.get("s"))
            if color is None or any(x <= number <= xx and y <= row_num <= yy for x, y, xx, yy in conditional):
                continue
            title = _cell_value(cell, strings)
            if title:
                material.append((address, title, color))
        if day and day.replace(day=1) == month_start:
            found_date = True
            output.extend((day.isoformat(), *entry) for entry in material)
    return found_date, output


def _read(archive, sheet, month_start, tab):
    infos = archive.infolist()
    if len(infos) > 1024 or sum(part.file_size for part in infos) > 2 * _MAX_ARCHIVE:
        raise ValueError("Workbook exceeds the import size limit")
    if len({part.filename for part in infos}) != len(infos):
        raise ValueError("Workbook contains duplicate parts")
    workbook = _xml(archive, "xl/workbook.xml")
    props = workbook.find(f"{_NS}workbookPr")
    if props is not None and props.get("date1904") in {"true", "1"}:
        raise ValueError("Workbooks using the 1904 date system are unsupported")
    rels = _xml(archive, "xl/_rels/workbook.xml.rels")
    targets = {
        rel.get("Id"): rel.get("Target", "") for rel in rels
        if rel.get("Type", "").endswith("/worksheet") and rel.get("TargetMode", "Internal") == "Internal"
    }
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = [_rich_text(item) for item in _xml(archive, "xl/sharedStrings.xml").findall(f"{_NS}si")]
    colors = _style_colors(archive)
    result = None
    for entry in workbook.findall(f"{_NS}sheets/{_NS}sheet"):
        if tab is not None and entry.get("name") != tab:
            continue
        target = targets.get(entry.get(_REL_ID))
        if not target:
            continue
        path = PurePosixPath(target.lstrip("/")) if target.startswith("/") else PurePosixPath("xl") / target
        if ".." in path.parts or path.parts[:1] != ("xl",):
            raise ValueError("Unsupported worksheet path")
        worksheet = _xml(archive, str(path))
        matched, rows = _sheet_rows(worksheet, sheet, month_start, tab is not None, strings, colors)
        if matched:
            if result is not None:
                raise ValueError("Multiple worksheets contain this month; specify a tab name")
            result = rows
    if result is None:
        raise ValueError("No matching worksheet and month dates; check the month and tab name")
    return result


def read_month(workbook: Union[Path, BinaryIO], sheet: SheetConfig, month: str,
               tab: Optional[str] = None) -> list[tuple[str, str, str, str]]:
    """Return local date, address, visible title and solid RGB for the requested month."""
    if sheet.layout != "daily_grid":
        raise ValueError("Workbook material fills require a daily_grid sheet configuration")
    if not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", month):
        raise ValueError("Month must use YYYY-MM")
    month_start = date.fromisoformat(month + "-01")
    try:
        handle = Path(workbook).open("rb") if isinstance(workbook, (Path, str)) else nullcontext(workbook)
        with handle as source:
            if source.seek(0, 2) > _MAX_ARCHIVE:
                raise ValueError("Workbook exceeds the import size limit")
            with ZipFile(source) as archive:
                return _read(archive, sheet, month_start, tab)
    except (BadZipFile, ET.ParseError, KeyError, OSError, RuntimeError, NotImplementedError) as exc:
        raise ValueError("Cannot read the workbook as a supported XLSX export") from exc
