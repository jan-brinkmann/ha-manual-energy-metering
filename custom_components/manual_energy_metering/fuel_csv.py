"""Import date-only vehicle histories from semicolon-separated fuel exports."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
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
}


def _number(value: str) -> float | None:
    """Parse a decimal comma or point without grouping, preserving blank fields."""
    return parse_csv_value(value.replace(",", ".")) if value else None


def _parse_row(row: dict[str, str], line: int) -> dict[str, Any] | None:
    """Decode full (1), partial (2) and initial (3) entries, skipping invalidated rows."""
    kind = row.get("tankart")
    if kind == "0":
        return None
    if kind and kind not in {"1", "2", "3"}:
        raise CsvTransferError("fuel_csv_invalid", str(line))
    try:
        point = datetime.strptime(row["datum"], "%d.%m.%Y").replace(
            hour=12, tzinfo=dt_util.get_default_time_zone()
        )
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
    fuel_type = _FUEL_NAMES.get(fuel_code)
    if fuel_type is None and fuel_code:
        raise CsvTransferError("fuel_csv_fuel_type", str(line))
    return {
        "timestamp": point,
        "value": odometer,
        "trip_distance": None if initial else trip,
        "liters": None if initial else liters,
        "amount": None if initial else amount,
        "fuel_type": fuel_type,
        "full_tank": None if initial or not kind else kind != "2",
        "initial": initial,
    }


def parse_fuel_csv(content: str, *, existing: bool = False) -> list[FuelReading]:
    """Validate a vehicle export and assign distinct local times in odometer order.

    For an existing vehicle, defer trip validation until the stored history is available.
    """
    reader = csv.reader(io.StringIO(content, newline=""), delimiter=";", strict=True)
    rows = []
    try:
        header = [cell.strip().casefold() for cell in next(reader, [])]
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

    rows.sort(
        key=lambda item: (
            item["timestamp"],
            item["value"] is None,
            item["value"],
            not item["initial"],
        )
    )
    previous_day = None
    minute = 0
    for item in rows:
        day = item["timestamp"]
        minute = minute + 1 if day == previous_day else 0
        if minute >= 12 * 60:
            raise CsvTransferError("fuel_csv_invalid", day.strftime("%d.%m.%Y"))
        item["timestamp"] = day + timedelta(minutes=minute)
        previous_day = day
    try:
        readings = FuelMeter.parse_readings(rows, require_distance=not existing)
    except (ValueError, OverflowError) as err:
        raise CsvTransferError("fuel_csv_readings", "") from err
    if history_too_long(readings):
        raise CsvTransferError("fuel_history_too_long", "")
    return readings


def read_uploaded_fuel_csv(
    hass: HomeAssistant, file_id: str, *, existing: bool = False
) -> list[dict[str, Any]]:
    """Read and release the temporary upload on the executor, retaining only receipt fields."""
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
