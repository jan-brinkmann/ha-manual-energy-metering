"""Exchange vehicle histories as semicolon-separated fuel receipts."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from operator import attrgetter
from typing import Any

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .csv_transfer import (
    MAX_CSV_BYTES,
    MAX_CSV_READINGS,
    CsvTransferError,
    decode_csv,
    parse_csv_value,
)
from .fuel import FuelMeter, FuelReading, history_too_long

FUEL_CSV_COLUMNS = (
    "Datum",
    "Km-Stand",
    "Teil-Km",
    "Spritmenge",
    "Kosten",
    "Währung",
    "Tankart",
    "Reifen",
    "Strecken",
    "Fahrweise",
    "Kraftstoff",
    "Bemerkung",
    "Verbrauch",
    "BC-Verbrauch",
    "BC-Spritmenge",
    "BC-Geschwindigkeit",
    "Tankstelle",
    "Land",
    "Großraum",
    "Ort",
    "Breitengrad",
    "Längengrad",
)
_FUEL_NAMES = {
    "1": "Diesel",
    "2": "Biodiesel",
    "3": "Pflanzenöl",
    "4": "Premium Diesel",
    "6": "Normalbenzin",
    "7": "Super",
    "8": "SuperPlus",
    "9": "Premium Benzin 100",
    "12": "LPG",
    "13": "CNG H",
    "14": "CNG L",
    "15": "Bioethanol",
    "16": "Zweitakt-Gemisch",
    "18": "Premium Benzin 95",
    "19": "Elektrizität",
    "20": "E10",
    "21": "AdBlue",
    "22": "Premium Benzin 100+",
    "23": "Wasserstoff",
    "24": "Ökostrom",
    "25": "GTL Diesel",
    "26": "HVO100",
}
_FUEL_CODES = {name: code for code, name in _FUEL_NAMES.items()}
_TIME = re.compile(
    r"(?<!\w)(?<!\d:)([0-9]{1,2}):([0-9]{2})(?:Uhr\b|(?![\w:]))", re.IGNORECASE
)
_DAY_NUMBER = r"[+-]?(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)"
_DAY_LABEL = r"seit\s+(?:dem\s+)?letzten\s+(?:Tankvorgang|Tanken)\b"
_DAYS = re.compile(
    rf"(?<![\w.,+-])({_DAY_NUMBER})\s*Tage?\b(?:\s+{_DAY_LABEL}|(?=\s*(?:$|[;,.!?)])))"
    rf"|\bTage?\s+{_DAY_LABEL}\s*[:=]\s*({_DAY_NUMBER})(?!\w|[.,]\d)",
    re.IGNORECASE,
)
_COLUMN_ALIASES = {
    "tachostand": "km-stand",
    "distanz": "teil-km",
    "gesamtkosten": "kosten",
}
_REQUIRED = {"datum", "spritmenge"}
_COLUMNS = _REQUIRED | {
    "km-stand",
    "teil-km",
    "kosten",
    "währung",
    "tankart",
    "kraftstoff",
    "bemerkung",
}


def _format_number(value: float | None) -> str:
    """Write decimal commas with at least two places and preserve extra precision."""
    if value is None:
        return ""
    whole, _, fraction = format(Decimal(str(value)), "f").partition(".")
    return f"{whole},{fraction.ljust(2, '0')}"


def _fuel_code(name: str | None) -> str:
    """Use standard codes when available and escape custom grades for spreadsheets."""
    if not name:
        return ""
    if name in _FUEL_CODES:
        return _FUEL_CODES[name]
    if name.isdecimal() or name.startswith(("=", "+", "-", "@", "'")):
        return "'" + name
    return name


def _csv_cell(column: str, value: str) -> str:
    """Always quote currency and remarks, escaping special characters in any field."""
    if column in {"Währung", "Bemerkung"} or any(char in value for char in ';"\r\n'):
        return '"' + value.replace('"', '""') + '"'
    return value


def _day_overrides(readings: Sequence[FuelReading]) -> dict[datetime, float]:
    """Compare exact purchase times before the CSV drops seconds and reverses the order."""
    overrides = {}
    previous = None
    for reading in sorted(readings, key=attrgetter("timestamp")):
        if reading.liters is None:
            continue
        days = reading.days_since_last_refueling
        if days is not None and days != reading.elapsed_days(previous):
            overrides[reading.timestamp] = days
        previous = reading.timestamp
    return overrides


def export_fuel_csv(readings: Sequence[FuelReading]) -> str:
    """Export local times and include differing day intervals in the remarks.

    Raise CsvTransferError if the file would exceed the import limits.
    """
    if len(readings) > MAX_CSV_READINGS:
        raise CsvTransferError("csv_too_many_readings", "Too many refuelings.")
    output = io.StringIO(newline="")
    output.write(";".join(FUEL_CSV_COLUMNS) + "\r\n")
    zone = dt_util.get_default_time_zone()
    overrides = _day_overrides(readings)
    # Keep chronological order within a minute when two purchases lose their seconds.
    ordered = sorted(
        readings,
        key=lambda item: item.timestamp.replace(second=0, microsecond=0),
        reverse=True,
    )
    for reading in ordered:
        point = reading.timestamp.astimezone(zone)
        kind = "1" if reading.full_tank else "2"
        remark = point.strftime("%H:%M Uhr")
        if (days := overrides.get(reading.timestamp)) is not None:
            unit = "Tag" if days == 1 else "Tage"
            remark += f"; {_format_number(days)} {unit} seit dem letzten Tankvorgang"
        row = {
            "Datum": point.strftime("%d.%m.%Y"),
            "Km-Stand": _format_number(reading.value),
            "Teil-Km": _format_number(reading.trip_distance),
            "Spritmenge": _format_number(reading.liters),
            "Kosten": _format_number(reading.amount),
            "Währung": "EUR" if reading.amount is not None else "",
            "Tankart": "3" if reading.liters is None else kind,
            "Kraftstoff": _fuel_code(reading.fuel_type),
            "Bemerkung": remark,
        }
        cells = (_csv_cell(column, row.get(column, "")) for column in FUEL_CSV_COLUMNS)
        output.write(";".join(cells) + "\r\n")
    content = "\ufeff" + output.getvalue()
    if len(content.encode("utf-8")) > MAX_CSV_BYTES:
        raise CsvTransferError("csv_invalid_size", "The CSV file is too large.")
    return content


def _number(value: str) -> float | None:
    """Parse a decimal comma or point without grouping, preserving blank fields."""
    return parse_csv_value(value.replace(",", ".")) if value else None


def _remark_time(remark: str, line: int) -> tuple[int, int] | None:
    """Extract the local time from free text or report conflicting times on this line."""
    times = {(int(match[1]), int(match[2])) for match in _TIME.finditer(remark)}
    if len(times) > 1:
        raise CsvTransferError("fuel_csv_multiple_times", str(line))
    return next(iter(times), None)


def _remark_days(remark: str, line: int) -> float | None:
    """Read an explicit interval from free text and reject conflicting day counts."""
    try:
        days = {
            _number(match[1] or match[2]) for match in _DAYS.finditer(remark)
        }
    except ValueError as err:
        raise CsvTransferError("fuel_csv_invalid_days", str(line)) from err
    if len(days) > 1:
        raise CsvTransferError("fuel_csv_invalid_days", str(line))
    return next(iter(days), None)


def _parse_row(row: dict[str, str], line: int) -> dict[str, Any] | None:
    """Decode full (1), partial (2) and initial (3) entries, skipping invalidated rows."""
    kind = row.get("tankart")
    if kind == "0":
        return None
    if kind and kind not in {"1", "2", "3"}:
        raise CsvTransferError("fuel_csv_invalid", str(line))
    remark = row.get("bemerkung", "")
    clock = _remark_time(remark, line)
    hour, minute = clock or (12, 0)
    try:
        zone = dt_util.get_default_time_zone()
        point = datetime.strptime(row["datum"], "%d.%m.%Y").replace(
            hour=hour, minute=minute, tzinfo=zone
        )
        if clock and dt_util.as_utc(point).astimezone(zone) != point:
            raise ValueError("Nonexistent local time")
        odometer = _number(row.get("km-stand", ""))
        trip = _number(row.get("teil-km", ""))
        liters = _number(row["spritmenge"])
        amount = _number(row.get("kosten", ""))
    except ValueError as err:
        raise CsvTransferError("fuel_csv_invalid", str(line)) from err
    initial = kind == "3" and not liters and not amount and not trip
    if (initial and odometer is None) or (
        not initial and (not liters or (trip is None and odometer is None))
    ):
        raise CsvTransferError("fuel_csv_invalid", str(line))
    if (
        not initial
        and amount is not None
        and row.get("währung", "EUR").upper() != "EUR"
    ):
        raise CsvTransferError("fuel_csv_currency", str(line))
    fuel_code = row.get("kraftstoff", "")
    if fuel_code.isdecimal() and fuel_code not in _FUEL_NAMES:
        raise CsvTransferError("fuel_csv_fuel_type", str(line))
    fuel_type = _FUEL_NAMES.get(fuel_code, fuel_code.removeprefix("'")) or None
    return {
        "timestamp": point,
        "time_from_csv": clock is not None,
        "value": odometer,
        "trip_distance": None if initial else trip,
        "days_since_last_refueling": None if initial else _remark_days(remark, line),
        "liters": None if initial else liters,
        "amount": None if initial else amount,
        "fuel_type": fuel_type,
        "full_tank": None if initial or not kind else kind != "2",
        "initial": initial,
    }


def parse_fuel_csv(content: str, *, existing: bool = False) -> list[FuelReading]:
    """Read local times and optional day intervals from a vehicle export.

    For an existing vehicle, defer trip validation until the stored history is available.
    """
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=";", strict=True)
    rows = []
    try:
        header = [cell.strip().casefold() for cell in next(reader, [])]
        if header:
            header[0] = header[0].removeprefix("\ufeff")
        columns = [_COLUMN_ALIASES.get(key, key) for key in header]
        if (
            not _REQUIRED.issubset(columns)
            or not {"km-stand", "teil-km"}.intersection(columns)
            or any(columns.count(key) > 1 for key in _COLUMNS)
        ):
            raise CsvTransferError("fuel_csv_header", "")
        for cells in reader:
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(columns):
                raise CsvTransferError("fuel_csv_invalid", str(reader.line_num))
            row = dict(zip(columns, (cell.strip() for cell in cells), strict=True))
            item = _parse_row(row, reader.line_num)
            if item is not None:
                rows.append(item)
                if len(rows) > MAX_CSV_READINGS:
                    raise CsvTransferError("fuel_csv_size", "")
    except csv.Error as err:
        raise CsvTransferError("fuel_csv_invalid", str(reader.line_num)) from err
    if not rows:
        raise CsvTransferError("fuel_csv_empty", "")

    try:
        readings = FuelMeter.parse_readings(
            rows, require_distance=not existing, assign_csv_times=True
        )
    except (ValueError, OverflowError) as err:
        raise CsvTransferError("fuel_csv_readings", "") from err
    if history_too_long(readings):
        raise CsvTransferError("fuel_history_too_long", "")
    return readings


def read_uploaded_fuel_csv(
    hass: HomeAssistant, file_id: str, *, existing: bool = False
) -> list[dict[str, Any]]:
    """Read and release the upload, retaining receipt fields and explicit-time markers."""
    try:
        with process_uploaded_file(hass, file_id) as path, path.open("rb") as file:
            content = decode_csv(file.read(MAX_CSV_BYTES + 1))
    except CsvTransferError as err:
        code = (
            "fuel_csv_size" if err.code == "csv_invalid_size" else "fuel_csv_encoding"
        )
        raise CsvTransferError(code, "") from err
    except (OSError, ValueError) as err:
        raise CsvTransferError("fuel_csv_upload", "") from err
    return [
        reading.as_dict(derived=False)
        for reading in parse_fuel_csv(content, existing=existing)
    ]
