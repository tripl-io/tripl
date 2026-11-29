"""Reading a tracking-plan CSV into rows: headers, delimiter, limits, cell checks.

Pure: no database. Every problem is reported with the file line it is on (the
header is line 1), so the preview can list them all at once instead of stopping
at the first.
"""

import csv
import io
from dataclasses import dataclass

from fastapi import HTTPException

from tripl.models.variable import VariableType

#: The file, in bytes once encoded as UTF-8. A plan of a few thousand rows is
#: well under it; the cap keeps one request from holding a worker on a huge file.
MAX_CSV_BYTES = 2 * 1024 * 1024
#: Data rows, blank lines left out.
MAX_CSV_ROWS = 5000

COLUMNS = (
    "event",
    "event_type",
    "description",
    "owner",
    "property",
    "property_type",
    "required",
)
REQUIRED_COLUMNS = ("event", "event_type")

# Spellings a spreadsheet header is likely to carry for each column.
_ALIASES = {
    "event_name": "event",
    "name": "event",
    "type": "event_type",
    "owner_email": "owner",
    "property_name": "property",
    "property_required": "required",
}

_TRUE = {"true", "yes", "y", "1", "required", "x"}
_FALSE = {"false", "no", "n", "0", "optional"}

EVENT_NAME_MAX = 500
EVENT_TYPE_NAME_MAX = 100
PROPERTY_NAME_MAX = 100


@dataclass(frozen=True)
class CsvRow:
    line: int
    event: str
    event_type: str
    description: str
    owner: str
    property: str
    property_type: VariableType | None
    #: None when the cell is blank: a new entry is then optional and an
    #: existing one keeps what it has.
    required: bool | None


@dataclass(frozen=True)
class CsvProblem:
    line: int
    message: str


@dataclass(frozen=True)
class ParsedCsv:
    rows: list[CsvRow]
    problems: list[CsvProblem]
    #: Data rows read, blank lines left out, the refused ones included.
    row_count: int


def _normalize_header(raw: str) -> str:
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    return _ALIASES.get(key, key)


def _delimiter(first_line: str) -> str:
    # Spreadsheets in many locales save "CSV" with semicolons, and some tools
    # export tabs; the header row says which one this file uses.
    counts = {sep: first_line.count(sep) for sep in (",", ";", "\t")}
    best = max(counts, key=lambda sep: counts[sep])
    return best if counts[best] else ","


def check_limits(text: str) -> None:
    size = len(text.encode("utf-8"))
    if size > MAX_CSV_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"The file is {size // 1024} KB; the import takes files up to "
                f"{MAX_CSV_BYTES // (1024 * 1024)} MB. Split it and import the parts one by one."
            ),
        )


def _parse_required(raw: str) -> bool | None:
    """True or False, or None for a blank cell (the file does not say)."""
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    if not value:
        return None
    raise ValueError(raw)


def _row_problems(cells: dict[str, str]) -> list[str]:
    problems: list[str] = []
    if not cells["event"]:
        problems.append("The event name is empty.")
    elif len(cells["event"]) > EVENT_NAME_MAX:
        problems.append(f"The event name is longer than {EVENT_NAME_MAX} characters.")
    if not cells["event_type"]:
        problems.append("The event type is empty.")
    elif len(cells["event_type"]) > EVENT_TYPE_NAME_MAX:
        problems.append(f"The event type is longer than {EVENT_TYPE_NAME_MAX} characters.")
    if cells["property"] and len(cells["property"]) > PROPERTY_NAME_MAX:
        problems.append(f"The property name is longer than {PROPERTY_NAME_MAX} characters.")
    if not cells["property"] and (cells["property_type"] or cells["required"]):
        problems.append("The row has a property type or required flag but no property name.")
    if cells["property_type"] and cells["property_type"] not in VariableType.__members__:
        allowed = ", ".join(VariableType.__members__)
        problems.append(f"Unknown property type '{cells['property_type']}'. Use one of: {allowed}.")
    try:
        _parse_required(cells["required"])
    except ValueError:
        problems.append(
            f"Cannot read required '{cells['required']}'. Use true or false (yes or no)."
        )
    return problems


def parse_plan_csv(text: str) -> ParsedCsv:
    """The file's rows and every problem found in them.

    Raises 413 for a file over the size limit and 422 for one over the row
    limit or with no usable header: those refuse the whole file, so there is
    nothing to preview.
    """
    check_limits(text)
    text = text.removeprefix("﻿")
    first_line = text.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(text), delimiter=_delimiter(first_line))
    try:
        header = next(reader, None)
    except csv.Error as exc:
        raise HTTPException(status_code=422, detail=f"Line 1: {exc}") from exc
    if not header or not any(cell.strip() for cell in header):
        raise HTTPException(
            status_code=422,
            detail="The file is empty. The first line must name the columns, starting with "
            "event and event_type.",
        )
    keys = [_normalize_header(cell) for cell in header]
    unknown = [raw.strip() for raw, key in zip(header, keys, strict=True) if key not in COLUMNS]
    missing = [col for col in REQUIRED_COLUMNS if col not in keys]
    duplicated = sorted({key for key in keys if key in COLUMNS and keys.count(key) > 1})
    header_problems: list[str] = []
    if missing:
        header_problems.append(f"Missing column(s): {', '.join(missing)}.")
    if unknown:
        header_problems.append(
            f"Unknown column(s): {', '.join(unknown)}. The columns are: {', '.join(COLUMNS)}."
        )
    if duplicated:
        header_problems.append(f"Column(s) named twice: {', '.join(duplicated)}.")
    if header_problems:
        raise HTTPException(status_code=422, detail="Line 1: " + " ".join(header_problems))

    rows: list[CsvRow] = []
    problems: list[CsvProblem] = []
    data_rows = 0
    while True:
        # line_num is where a record ends; a quoted cell can span lines, so a
        # row is reported at the line where it starts.
        line = reader.line_num + 1
        try:
            record = next(reader, None)
        except csv.Error as exc:
            problems.append(CsvProblem(line=line, message=f"Cannot read the row: {exc}"))
            break
        if record is None:
            break
        if not any(cell.strip() for cell in record):
            continue
        data_rows += 1
        if data_rows > MAX_CSV_ROWS:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"The file has more than {MAX_CSV_ROWS} rows. Split it and import the "
                    "parts one by one."
                ),
            )
        if len(record) > len(keys):
            problems.append(
                CsvProblem(
                    line=line,
                    message=f"The row has {len(record)} cells; the header names {len(keys)}.",
                )
            )
            continue
        cells = dict.fromkeys(COLUMNS, "")
        for key, value in zip(keys, record, strict=False):
            cells[key] = value.strip()
        cells["property_type"] = cells["property_type"].lower()
        row_problems = _row_problems(cells)
        if row_problems:
            problems.extend(CsvProblem(line=line, message=message) for message in row_problems)
            continue
        rows.append(
            CsvRow(
                line=line,
                event=cells["event"],
                event_type=cells["event_type"],
                description=cells["description"],
                owner=cells["owner"].lower(),
                property=cells["property"],
                property_type=(
                    VariableType(cells["property_type"]) if cells["property_type"] else None
                ),
                required=_parse_required(cells["required"]),
            )
        )
    return ParsedCsv(rows=rows, problems=problems, row_count=data_rows)
