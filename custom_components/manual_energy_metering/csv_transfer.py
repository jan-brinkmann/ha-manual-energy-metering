"""Portable CSV import, unit conversion, and export for meter histories."""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import math
import re
from typing import Any
import unicodedata

CSV_FORMAT_VERSION = "1"
STATISTICS_CSV_FORMAT_VERSION = "2"
CSV_COLUMNS = (
    "format_version",
    "meter_name",
    "meter_type",
    "unit",
    "timestamp",
    "value",
)
LEGACY_STATISTICS_CSV_COLUMNS = (
    "format_version",
    "meter_name",
    "meter_type",
    "unit",
    "source_statistic_id",
    "start",
    "end",
    "state",
    "change",
    "sum",
)
STATISTICS_CSV_COLUMNS = (
    *LEGACY_STATISTICS_CSV_COLUMNS,
    "original_change",
)
MAX_CSV_BYTES = 20 * 1024 * 1024
MAX_CSV_READINGS = 100_000
MAX_METER_NAME_LENGTH = 255
ONE_HOUR = timedelta(hours=1)
CONF_GAS_CALORIFIC_VALUE = "gas_calorific_value"
CONF_GAS_CORRECTION_FACTOR = "gas_correction_factor"
_NUMBER_PATTERN = re.compile(
    r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"
)
# Match Home Assistant's thermochemical calorie, US therm, and US gallon.
# Scales express one unit in kWh or m³, respectively.
_ENERGY_SCALES = {
    "cal": 4.184 / 3_600_000,
    "Gcal": 4.184e9 / 3_600_000,
    "GJ": 1e9 / 3_600_000,
    "GWh": 1e6,
    "J": 1 / 3_600_000,
    "kcal": 4184 / 3_600_000,
    "kJ": 1000 / 3_600_000,
    "kWh": 1.0,
    "Mcal": 4_184_000 / 3_600_000,
    "MJ": 1e6 / 3_600_000,
    "mWh": 1e-6,
    "MWh": 1000.0,
    "thm": 105_480_400 / 3_600_000,
    "TWh": 1e9,
    "Wh": 0.001,
}
_CUBIC_FOOT_IN_CUBIC_METERS = 0.3048**3
_VOLUME_SCALES = {
    "CCF": 100 * _CUBIC_FOOT_IN_CUBIC_METERS,
    "ft³": _CUBIC_FOOT_IN_CUBIC_METERS,
    "gal": 231 * 0.0254**3,
    "L": 0.001,
    "MCF": 1000 * _CUBIC_FOOT_IN_CUBIC_METERS,
    "m³": 1.0,
}
METER_UNITS = {
    "electricity": tuple(_ENERGY_SCALES),
    "gas": (*(unit for unit in _VOLUME_SCALES if unit != "gal"), *_ENERGY_SCALES),
    "water": tuple(_VOLUME_SCALES),
}
_UNIT_SCALES = _ENERGY_SCALES | _VOLUME_SCALES


def meter_unit_class(unit: str) -> str:
    """Return the recorder unit class of a supported meter unit."""
    return "volume" if unit in _VOLUME_SCALES else "energy"


class CsvTransferError(ValueError):
    """Represent a stable CSV validation failure."""

    def __init__(self, code: str, message: str) -> None:
        """Initialize an import error with a frontend-localizable code."""
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class GasConversion:
    """Gas calorific value and volume correction used to convert meter data."""

    calorific_value: float = 11.0
    correction_factor: float = 0.95

    @property
    def kwh_per_cubic_meter(self) -> float:
        """Return the energy per cubic meter measured at the meter."""
        return self.calorific_value * self.correction_factor

    @classmethod
    def from_input(cls, values: Mapping[str, Any]) -> GasConversion:
        """Read factors with defaults and raise CsvTransferError for invalid input."""
        try:
            calorific_value = values.get(
                CONF_GAS_CALORIFIC_VALUE, DEFAULT_GAS_CONVERSION.calorific_value
            )
            correction_factor = values.get(
                CONF_GAS_CORRECTION_FACTOR, DEFAULT_GAS_CONVERSION.correction_factor
            )
            if isinstance(calorific_value, bool) or isinstance(
                correction_factor, bool
            ):
                raise ValueError
            factors = cls(float(calorific_value), float(correction_factor))
            if all(
                math.isfinite(value) and value > 0
                for value in (
                    factors.calorific_value,
                    factors.correction_factor,
                    factors.kwh_per_cubic_meter,
                )
            ):
                return factors
        except (TypeError, ValueError, OverflowError):
            pass
        raise CsvTransferError(
            "invalid_gas_conversion",
            "The calorific value, correction factor, and their product must "
            "be positive and finite.",
        )

    def as_input(self) -> dict[str, float]:
        """Return the factor fields used by setup and CSV requests."""
        return {
            CONF_GAS_CALORIFIC_VALUE: self.calorific_value,
            CONF_GAS_CORRECTION_FACTOR: self.correction_factor,
        }


DEFAULT_GAS_CONVERSION = GasConversion()


@dataclass(frozen=True, slots=True)
class CsvReading:
    """One validated reading decoded from CSV."""

    timestamp: datetime
    value: float


@dataclass(frozen=True, slots=True)
class CsvStatisticsHour:
    """One hourly long-term statistic exported from Home Assistant."""

    start: datetime
    end: datetime
    state: float | None
    change: float
    sum: float
    original_change: float | None = None


@dataclass(frozen=True, slots=True)
class MeterCsv:
    """Validated meter metadata and readings decoded from CSV."""

    name: str
    meter_type: str
    unit: str
    readings: tuple[CsvReading, ...]
    format_version: str = CSV_FORMAT_VERSION
    source_statistic_id: str | None = None
    statistics: tuple[CsvStatisticsHour, ...] = ()
    excluded_hour_starts: tuple[datetime, ...] = ()


def csv_unit_options(
    meter_type: str, source_unit: str, *, allow_gas_conversion: bool = False
) -> tuple[str, ...]:
    """Return the source unit first, with both gas quantities when enabled."""
    meter_units = METER_UNITS.get(meter_type, ())
    if source_unit not in meter_units:
        return (source_unit,)
    source_class = meter_unit_class(source_unit)
    same_quantity = (
        unit
        for unit in meter_units
        if unit != source_unit and meter_unit_class(unit) == source_class
    )
    other_quantity = (
        unit
        for unit in meter_units
        if allow_gas_conversion and meter_unit_class(unit) != source_class
    )
    return (source_unit, *same_quantity, *other_quantity)


def convert_meter_value(
    value: float,
    meter_type: str,
    source_unit: str,
    target_unit: str,
    *,
    gas_conversion: GasConversion | None = None,
) -> float:
    """Convert a value or raise CsvTransferError for invalid values or units."""
    meter_units = METER_UNITS.get(meter_type, ())
    if source_unit not in meter_units or target_unit not in meter_units:
        raise CsvTransferError(
            "csv_invalid_meter", "The meter type and unit are incompatible."
        )
    numeric_value = float(value)
    if not math.isfinite(numeric_value):
        raise CsvTransferError(
            "csv_invalid_value", "A converted meter value is not finite."
        )
    if source_unit == target_unit:
        return numeric_value
    factor = _UNIT_SCALES[source_unit] / _UNIT_SCALES[target_unit]
    source_class = meter_unit_class(source_unit)
    if source_class != meter_unit_class(target_unit):
        if gas_conversion is None:
            raise CsvTransferError(
                "csv_invalid_meter", "This meter unit cannot be converted."
            )
        energy_per_volume = gas_conversion.kwh_per_cubic_meter
        if not math.isfinite(energy_per_volume) or energy_per_volume <= 0:
            raise CsvTransferError(
                "invalid_gas_conversion", "The gas conversion factor is out of range."
            )
        factor = (
            factor * energy_per_volume
            if source_class == "volume"
            else factor / energy_per_volume
        )
        if not math.isfinite(factor) or factor <= 0:
            raise CsvTransferError(
                "invalid_gas_conversion", "The gas conversion factor is out of range."
            )
    converted = numeric_value * factor
    if not math.isfinite(converted):
        raise CsvTransferError(
            "csv_invalid_value", "A converted meter value is not finite."
        )
    return converted


def convert_readings_unit(
    readings: Iterable[Any],
    meter_type: str,
    source_unit: str,
    target_unit: str,
    *,
    gas_conversion: GasConversion | None = None,
) -> tuple[CsvReading, ...]:
    """Convert timestamped readings to the requested meter unit."""
    return tuple(
        CsvReading(
            reading.timestamp,
            convert_meter_value(
                reading.value,
                meter_type,
                source_unit,
                target_unit,
                gas_conversion=gas_conversion,
            ),
        )
        for reading in readings
    )


def convert_meter_csv_unit(
    meter: MeterCsv,
    target_unit: str,
    *,
    gas_conversion: GasConversion | None = None,
) -> MeterCsv:
    """Convert imported readings and hourly statistics to the selected unit."""
    target_unit = str(target_unit).strip()
    convert_meter_value(
        0, meter.meter_type, meter.unit, target_unit, gas_conversion=gas_conversion
    )
    readings = convert_readings_unit(
        meter.readings,
        meter.meter_type,
        meter.unit,
        target_unit,
        gas_conversion=gas_conversion,
    )

    def convert_optional(value: float | None) -> float | None:
        """Convert an optional numeric CSV field while preserving null values."""
        return (
            None
            if value is None
            else convert_meter_value(
                value,
                meter.meter_type,
                meter.unit,
                target_unit,
                gas_conversion=gas_conversion,
            )
        )

    statistics = tuple(
        CsvStatisticsHour(
            start=item.start,
            end=item.end,
            state=convert_optional(item.state),
            change=convert_meter_value(
                item.change,
                meter.meter_type,
                meter.unit,
                target_unit,
                gas_conversion=gas_conversion,
            ),
            sum=convert_meter_value(
                item.sum,
                meter.meter_type,
                meter.unit,
                target_unit,
                gas_conversion=gas_conversion,
            ),
            original_change=convert_optional(item.original_change),
        )
        for item in meter.statistics
    )
    return MeterCsv(
        name=meter.name,
        meter_type=meter.meter_type,
        unit=target_unit,
        readings=readings,
        format_version=meter.format_version,
        source_statistic_id=meter.source_statistic_id,
        statistics=statistics,
        excluded_hour_starts=meter.excluded_hour_starts,
    )


def clamp_negative_statistics_changes(
    statistics: Iterable[CsvStatisticsHour],
) -> tuple[
    tuple[CsvStatisticsHour, ...], tuple[tuple[datetime, float], ...]
]:
    """Replace negative hourly consumption and rebuild the cumulative sum."""
    normalized: list[CsvStatisticsHour] = []
    corrected_changes: list[tuple[datetime, float]] = []
    cumulative = 0.0
    for item in sorted(statistics, key=lambda entry: entry.start):
        change = float(item.change)
        original_change = item.original_change
        if not math.isfinite(change):
            raise CsvTransferError(
                "statistics_invalid_data",
                "The statistic contains a non-finite hourly change.",
            )
        if change < 0:
            corrected_changes.append((item.start, change))
            original_change = change
            change = 0.0
        cumulative = math.fsum((cumulative, change))
        normalized.append(
            CsvStatisticsHour(
                start=item.start,
                end=item.end,
                state=item.state,
                change=change,
                sum=cumulative,
                original_change=original_change,
            )
        )
    return tuple(normalized), tuple(corrected_changes)


def validate_meter_name(value: Any) -> str:
    """Return a usable meter name or raise a stable validation error."""
    name = str(value).strip()
    if not name or len(name) > MAX_METER_NAME_LENGTH:
        raise CsvTransferError("csv_invalid_name", "Invalid meter name.")
    return name


def decode_csv(data: bytes) -> str:
    """Decode a bounded UTF-8 CSV payload, accepting an optional BOM."""
    if not data or len(data) > MAX_CSV_BYTES:
        raise CsvTransferError("csv_invalid_size", "Invalid CSV file size.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise CsvTransferError(
            "csv_invalid_encoding", "The CSV file is not valid UTF-8."
        ) from err


def parse_meter_csv_bytes(data: bytes) -> MeterCsv:
    """Decode and validate an exported meter CSV file."""
    return parse_meter_csv(decode_csv(data))


def parse_meter_csv(content: str) -> MeterCsv:
    """Validate CSV structure, metadata, timestamps, and monotonic values."""
    try:
        rows = [
            row
            for row in csv.reader(io.StringIO(content, newline=""), strict=True)
            if any(cell.strip() for cell in row)
        ]
    except csv.Error as err:
        raise CsvTransferError("csv_invalid_format", "Invalid CSV syntax.") from err
    if not rows or len(rows) < 2:
        raise CsvTransferError(
            "csv_invalid_format", "The CSV header or metadata row is invalid."
        )

    header = tuple(rows[0])
    if header == CSV_COLUMNS:
        return _parse_reading_rows(rows[1:])
    if header == STATISTICS_CSV_COLUMNS:
        return _parse_statistics_rows(rows[1:], has_original_change=True)
    if header == LEGACY_STATISTICS_CSV_COLUMNS:
        return _parse_statistics_rows(rows[1:], has_original_change=False)
    raise CsvTransferError(
        "csv_invalid_format", "The CSV header is not supported."
    )


def _parse_reading_rows(rows: list[list[str]]) -> MeterCsv:
    """Parse version 1 CSV rows containing original meter readings."""

    metadata: tuple[str, str, str, str] | None = None
    readings: list[CsvReading] = []
    empty_reading_row = False
    for row in rows:
        if len(row) != len(CSV_COLUMNS):
            raise CsvTransferError(
                "csv_invalid_format", "A CSV row has an invalid column count."
            )
        row_metadata = tuple(cell.strip() for cell in row[:4])
        if metadata is None:
            metadata = row_metadata
        elif row_metadata != metadata:
            raise CsvTransferError(
                "csv_inconsistent_metadata",
                "Meter metadata differs between CSV rows.",
            )

        timestamp_text = row[4].strip()
        value_text = row[5].strip()
        if not timestamp_text and not value_text:
            empty_reading_row = True
            continue
        if not timestamp_text or not value_text:
            raise CsvTransferError(
                "csv_invalid_reading", "A timestamp or meter value is missing."
            )
        if len(readings) >= MAX_CSV_READINGS:
            raise CsvTransferError(
                "csv_too_many_readings", "The CSV file contains too many readings."
            )
        readings.append(
            CsvReading(
                timestamp=_parse_timestamp(timestamp_text),
                value=parse_csv_value(value_text),
            )
        )

    assert metadata is not None
    version, name, meter_type, unit = metadata
    if version != CSV_FORMAT_VERSION:
        raise CsvTransferError(
            "csv_unsupported_version", "Unsupported CSV format version."
        )
    name = validate_meter_name(name)
    if unit not in METER_UNITS.get(meter_type, ()):
        raise CsvTransferError(
            "csv_invalid_meter", "The meter type and unit are incompatible."
        )
    if empty_reading_row and readings:
        raise CsvTransferError(
            "csv_invalid_reading", "An empty reading row is mixed with readings."
        )

    ordered = sorted(readings, key=lambda reading: reading.timestamp)
    previous: CsvReading | None = None
    for reading in ordered:
        if previous is not None:
            if reading.timestamp == previous.timestamp:
                raise CsvTransferError(
                    "csv_duplicate_timestamp",
                    "Only one reading is allowed per timestamp.",
                )
            if reading.value < previous.value:
                raise CsvTransferError(
                    "csv_non_monotonic",
                    "Meter readings must not decrease.",
                )
        previous = reading
    return MeterCsv(
        name,
        meter_type,
        unit,
        tuple(ordered),
        format_version=CSV_FORMAT_VERSION,
    )


def _parse_statistics_rows(
    rows: list[list[str]], *, has_original_change: bool
) -> MeterCsv:
    """Parse version 2 rows and derive a monotonic synthetic meter timeline."""
    expected_columns = (
        STATISTICS_CSV_COLUMNS
        if has_original_change
        else LEGACY_STATISTICS_CSV_COLUMNS
    )
    metadata: tuple[str, str, str, str, str] | None = None
    statistics: list[CsvStatisticsHour] = []
    for row in rows:
        if len(row) != len(expected_columns):
            raise CsvTransferError(
                "csv_invalid_format", "A CSV row has an invalid column count."
            )
        row_metadata = tuple(cell.strip() for cell in row[:5])
        if metadata is None:
            metadata = row_metadata
        elif row_metadata != metadata:
            raise CsvTransferError(
                "csv_inconsistent_metadata",
                "Meter metadata differs between CSV rows.",
            )
        if len(statistics) >= MAX_CSV_READINGS:
            raise CsvTransferError(
                "csv_too_many_readings", "The CSV file contains too many hours."
            )

        start = _parse_timestamp(row[5].strip())
        end = _parse_timestamp(row[6].strip())
        if (
            start.minute
            or start.second
            or start.microsecond
            or end != start + ONE_HOUR
        ):
            raise CsvTransferError(
                "csv_invalid_timestamp",
                "Statistics rows must describe one complete UTC hour.",
            )
        state_text = row[7].strip()
        change = parse_csv_value(row[8].strip())
        original_change_text = row[10].strip() if has_original_change else ""
        original_change = (
            _parse_finite_number(original_change_text)
            if original_change_text
            else None
        )
        if original_change is not None and (
            original_change >= 0 or change != 0
        ):
            raise CsvTransferError(
                "csv_invalid_value",
                "An original hourly change must be negative and replace a zero.",
            )
        statistics.append(
            CsvStatisticsHour(
                start=start,
                end=end,
                state=parse_csv_value(state_text) if state_text else None,
                change=change,
                sum=_parse_finite_number(row[9].strip()),
                original_change=original_change,
            )
        )

    assert metadata is not None
    version, name, meter_type, unit, source_statistic_id = metadata
    if version != STATISTICS_CSV_FORMAT_VERSION:
        raise CsvTransferError(
            "csv_unsupported_version", "Unsupported CSV format version."
        )
    name = validate_meter_name(name)
    if unit not in METER_UNITS.get(meter_type, ()):
        raise CsvTransferError(
            "csv_invalid_meter", "The meter type and unit are incompatible."
        )
    if not source_statistic_id or len(source_statistic_id) > 255:
        raise CsvTransferError(
            "csv_invalid_format", "The source statistic ID is invalid."
        )

    ordered = sorted(statistics, key=lambda item: item.start)
    excluded_hour_starts: list[datetime] = []
    previous: CsvStatisticsHour | None = None
    for item in ordered:
        if previous is not None:
            if item.start < previous.end:
                code = (
                    "csv_duplicate_timestamp"
                    if item.start == previous.start
                    else "csv_invalid_timestamp"
                )
                raise CsvTransferError(code, "Statistics hours overlap.")
            gap_start = previous.end
            gap_hours = int(
                (item.start - gap_start).total_seconds()
                // ONE_HOUR.total_seconds()
            )
            if (
                len(ordered) + len(excluded_hour_starts) + gap_hours
                > MAX_CSV_READINGS
            ):
                raise CsvTransferError(
                    "csv_too_many_readings",
                    "The statistics timeline contains too many hours.",
                )
            while gap_start < item.start:
                excluded_hour_starts.append(gap_start)
                gap_start += ONE_HOUR
        previous = item

    total_change = math.fsum(item.change for item in ordered)
    last_state = ordered[-1].state
    baseline = 0.0
    if last_state is not None:
        candidate = last_state - total_change
        if candidate >= -1e-9:
            baseline = max(0.0, candidate)

    readings_by_timestamp: dict[datetime, float] = {
        ordered[0].start: baseline
    }
    cumulative = baseline
    previous_end = ordered[0].start
    for item in ordered:
        if item.start > previous_end:
            readings_by_timestamp[item.start] = cumulative
        cumulative = math.fsum((cumulative, item.change))
        readings_by_timestamp[item.end] = cumulative
        previous_end = item.end

    readings = tuple(
        CsvReading(timestamp, value)
        for timestamp, value in sorted(readings_by_timestamp.items())
    )
    return MeterCsv(
        name,
        meter_type,
        unit,
        readings,
        format_version=STATISTICS_CSV_FORMAT_VERSION,
        source_statistic_id=source_statistic_id,
        statistics=tuple(ordered),
        excluded_hour_starts=tuple(excluded_hour_starts),
    )


def export_meter_csv(
    name: str,
    meter_type: str,
    unit: str,
    readings: Iterable[Any],
) -> str:
    """Serialize all original readings in a stable, spreadsheet-friendly CSV."""
    validated_name = validate_meter_name(name)
    if unit not in METER_UNITS.get(meter_type, ()):
        raise CsvTransferError(
            "csv_invalid_meter", "The meter type and unit are incompatible."
        )
    items = list(readings)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    if not items:
        writer.writerow(
            (CSV_FORMAT_VERSION, validated_name, meter_type, unit, "", "")
        )
    else:
        for reading in items:
            timestamp = reading.timestamp
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise CsvTransferError(
                    "csv_invalid_reading", "A timestamp has no timezone."
                )
            writer.writerow(
                (
                    CSV_FORMAT_VERSION,
                    validated_name,
                    meter_type,
                    unit,
                    timestamp.astimezone(timezone.utc).isoformat(),
                    repr(float(reading.value)),
                )
            )
    return "\ufeff" + output.getvalue()


def export_statistics_csv(
    name: str,
    meter_type: str,
    unit: str,
    source_statistic_id: str,
    statistics: Iterable[CsvStatisticsHour],
) -> str:
    """Serialize hourly long-term statistics without inventing missing hours."""
    validated_name = validate_meter_name(name)
    if unit not in METER_UNITS.get(meter_type, ()):
        raise CsvTransferError(
            "csv_invalid_meter", "The meter type and unit are incompatible."
        )
    source_statistic_id = source_statistic_id.strip()
    if not source_statistic_id or len(source_statistic_id) > 255:
        raise CsvTransferError(
            "csv_invalid_format", "The source statistic ID is invalid."
        )
    items = sorted(statistics, key=lambda item: item.start)
    if not items:
        raise CsvTransferError(
            "statistics_empty", "The selected statistic has no hourly data."
        )
    if len(items) > MAX_CSV_READINGS:
        raise CsvTransferError(
            "csv_too_many_readings", "The statistic contains too many hours."
        )

    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(STATISTICS_CSV_COLUMNS)
    previous_end: datetime | None = None
    timeline_hours = 0
    for item in items:
        start = _as_utc_hour(item.start)
        end = _as_utc(item.end)
        if end != start + ONE_HOUR or (
            previous_end is not None and start < previous_end
        ):
            raise CsvTransferError(
                "csv_invalid_timestamp", "Statistics hours overlap or are invalid."
            )
        if previous_end is not None:
            timeline_hours += int(
                (start - previous_end).total_seconds()
                // ONE_HOUR.total_seconds()
            )
        timeline_hours += 1
        if timeline_hours > MAX_CSV_READINGS:
            raise CsvTransferError(
                "csv_too_many_readings",
                "The statistics timeline contains too many hours.",
            )
        state = "" if item.state is None else repr(_validated_value(item.state))
        change = _validated_value(item.change)
        total = _parse_finite_number(repr(float(item.sum)))
        original_change = ""
        if item.original_change is not None:
            parsed_original_change = _parse_finite_number(
                repr(float(item.original_change))
            )
            if parsed_original_change >= 0 or change != 0:
                raise CsvTransferError(
                    "csv_invalid_value",
                    "An original hourly change must be negative and replace a zero.",
                )
            original_change = repr(parsed_original_change)
        writer.writerow(
            (
                STATISTICS_CSV_FORMAT_VERSION,
                validated_name,
                meter_type,
                unit,
                source_statistic_id,
                start.isoformat(),
                end.isoformat(),
                state,
                repr(change),
                repr(total),
                original_change,
            )
        )
        previous_end = end

    content = "\ufeff" + output.getvalue()
    if len(content.encode("utf-8")) > MAX_CSV_BYTES:
        raise CsvTransferError("csv_invalid_size", "The CSV file is too large.")
    return content


def export_filename(name: str) -> str:
    """Return a portable filename without losing the name inside the CSV."""
    ascii_name = (
        unicodedata.normalize("NFKD", validate_meter_name(name))
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-") or "meter"
    return f"manual-energy-metering-{slug}.csv"


def _parse_timestamp(value: str) -> datetime:
    """Parse an ISO timestamp and normalize it to UTC."""
    normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        timestamp = datetime.fromisoformat(normalized)
    except ValueError as err:
        raise CsvTransferError(
            "csv_invalid_timestamp", "A CSV timestamp is invalid."
        ) from err
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise CsvTransferError(
            "csv_invalid_timestamp", "CSV timestamps must include a timezone."
        )
    return timestamp.astimezone(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """Normalize one aware timestamp to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise CsvTransferError(
            "csv_invalid_timestamp", "CSV timestamps must include a timezone."
        )
    return value.astimezone(timezone.utc)


def _as_utc_hour(value: datetime) -> datetime:
    """Normalize and validate the beginning of one UTC statistics hour."""
    timestamp = _as_utc(value)
    if timestamp.minute or timestamp.second or timestamp.microsecond:
        raise CsvTransferError(
            "csv_invalid_timestamp", "Statistics must start at a full UTC hour."
        )
    return timestamp


def parse_csv_value(value: str) -> float:
    """Parse one locale-independent, finite, non-negative meter value."""
    parsed = _parse_finite_number(value)
    if parsed < 0:
        raise CsvTransferError(
            "csv_invalid_value", "A CSV meter value is invalid."
        )
    return parsed


def _parse_finite_number(value: str) -> float:
    """Parse one locale-independent finite number."""
    if not _NUMBER_PATTERN.fullmatch(value):
        raise CsvTransferError(
            "csv_invalid_value", "A CSV meter value is invalid."
        )
    parsed = float(value)
    if not math.isfinite(parsed):
        raise CsvTransferError(
            "csv_invalid_value", "A CSV meter value is invalid."
        )
    return parsed


def _validated_value(value: float) -> float:
    """Validate a programmatically supplied non-negative statistic value."""
    return parse_csv_value(repr(float(value)))
