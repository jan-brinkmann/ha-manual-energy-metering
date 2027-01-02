"""Store vehicle refuelings and derive their chronological measurements."""

from __future__ import annotations

import logging
import math
from bisect import bisect_left, bisect_right, insort
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from heapq import merge
from itertools import repeat
from operator import attrgetter
from typing import Any, ClassVar

from homeassistant.util import dt as dt_util

from .interpolation import (
    Reading,
    interpolate_ordered_value,
    validate_readings,
)
from .meter import BaseMeter, ReadingError, ReadingHistory

_LOGGER = logging.getLogger(__name__)
FUEL_FIELDS = (
    "trip_distance",
    "days_since_last_refueling",
    "liters",
    "amount",
    "fuel_type",
    "full_tank",
)
FLEET_FIELDS = (
    "days_since_last_refueling",
    "total_liters",
    "total_amount",
    "total_distance",
    "average_consumption",
    "average_price_per_liter",
    "average_cost_per_100km",
    "average_days_since_last_refueling",
)
MAX_FUEL_HISTORY_YEARS = 100


@dataclass(frozen=True, slots=True)
class FuelGap:
    """Mark the time a measurement became unavailable without inventing a value."""

    timestamp: datetime
    value: None = None


@dataclass(frozen=True, slots=True)
class FuelReading(Reading[float | None]):
    """A fuel receipt or an initial odometer reading without a purchase."""

    allow_missing: ClassVar[bool] = True
    liters: float | None
    amount: float | None
    fuel_type: str | None
    trip_distance: float | None = None
    days_since_last_refueling: float | None = None
    days_automatic: bool = True
    recorded_full_tank: bool | None = None
    time_from_csv: bool = field(default=False, compare=False, repr=False)
    distance: float | None = None
    consumption: float | None = None
    cost_per_100km: float | None = None
    total_liters: float = 0.0
    total_amount: float | None = None
    total_distance: float = 0.0
    average_consumption: float | None = None
    average_price_per_liter: float | None = None
    average_cost_per_100km: float | None = None
    average_days_since_last_refueling: float | None = None

    @property
    def full_tank(self) -> bool:
        """Treat purchases without a recorded flag as full until the flag is supplied."""
        return self.liters is not None and self.recorded_full_tank is not False

    @property
    def price_per_liter(self) -> float | None:
        """Return the effective price in euros per liter for a purchase."""
        if self.liters is None or self.amount is None:
            return None
        return self.amount / self.liters

    def elapsed_days(self, previous: datetime | None) -> float | None:
        """Measure the elapsed time since the preceding purchase in 24-hour days."""
        return (self.timestamp - previous) / timedelta(days=1) if previous else None

    def as_dict(self, *, derived: bool = True) -> dict[str, Any]:
        """Persist the interval and its origin, optionally including other measurements."""
        data = {
            "timestamp": self.timestamp.isoformat(),
            "value": self.value,
            "trip_distance": self.trip_distance,
            "liters": self.liters,
            "amount": self.amount,
            "fuel_type": self.fuel_type,
        }
        if self.liters is None:
            data["initial"] = True
        else:
            data["days_since_last_refueling"] = self.days_since_last_refueling
            data["days_automatic"] = self.days_automatic
            if derived or self.recorded_full_tank is not None:
                data["full_tank"] = self.full_tank
        if self.time_from_csv and not derived:
            data["time_from_csv"] = True
        if derived:
            data.update(
                distance=self.distance,
                consumption=self.consumption,
                price_per_liter=self.price_per_liter,
                cost_per_100km=self.cost_per_100km,
                total_liters=self.total_liters,
                total_amount=self.total_amount,
                total_distance=self.total_distance,
                average_consumption=self.average_consumption,
                average_price_per_liter=self.average_price_per_liter,
                average_cost_per_100km=self.average_cost_per_100km,
                average_days_since_last_refueling=self.average_days_since_last_refueling,
            )
        return data


@dataclass(slots=True)
class _TankInterval:
    """Track one vehicle's open interval and the purchases to backfill on closure."""

    indexes: list[int] = field(default_factory=list)
    liters: Decimal = Decimal(0)
    distance: Decimal | None = Decimal(0)
    amount: Decimal | None = Decimal(0)


def history_too_long(points: Sequence[Reading[float | None] | FuelGap]) -> bool:
    """Reject spans beyond the UTC anniversary of the first receipt."""
    if not points:
        return False
    start = points[0].timestamp
    end = points[-1].timestamp
    years = end.year - start.year
    if years != MAX_FUEL_HISTORY_YEARS:
        return years > MAX_FUEL_HISTORY_YEARS
    return (end.month, end.day, end.time()) > (start.month, start.day, start.time())


def _match_receipt(
    candidates: list[FuelReading], incoming: FuelReading, saved: list[FuelReading]
) -> FuelReading | None:
    """Match saved purchases by volume and mileage or reject an uncertain assignment."""
    matches = []
    uncertain = False
    for stored in candidates:
        if stored.liters != incoming.liters:
            continue
        if stored.value is not None and incoming.value is not None:
            if stored.value != incoming.value:
                continue
        else:
            distance = incoming.trip_distance
            if distance is None and incoming.value is not None:
                # The export may omit intervening purchases. Use the saved predecessor.
                index = bisect_left(
                    saved, stored.timestamp, key=attrgetter("timestamp")
                )
                if index and saved[index - 1].value is not None:
                    distance = float(
                        Decimal(str(incoming.value))
                        - Decimal(str(saved[index - 1].value))
                    )
            if stored.distance is None or distance is None:
                uncertain = True
                continue
            if stored.distance != distance:
                # With no explicit trip, the CSV time cannot establish which stop came first.
                if incoming.trip_distance is None:
                    uncertain = True
                continue
        matches.append(stored)
    if not matches and not uncertain:
        return None
    if len(matches) == 1 and not uncertain:
        return matches[0]
    for stored in matches:
        if stored.timestamp == incoming.timestamp:
            return stored
    if incoming.time_from_csv:
        minute = incoming.timestamp.replace(second=0, microsecond=0)
        same_minute = [
            row
            for row in matches
            if row.timestamp.replace(second=0, microsecond=0) == minute
        ]
        if len(same_minute) == 1:
            return same_minute[0]
    raise ReadingError("fuel_csv_ambiguous", "Ambiguous refueling on the import date")


def _import_timestamp(
    incoming: FuelReading, day_readings: list[FuelReading]
) -> datetime:
    """Keep explicit CSV times and place date-only purchases around saved odometers."""
    point = incoming.timestamp
    occupied = {item.timestamp for item in day_readings}
    if incoming.time_from_csv:
        if point in occupied:
            raise ReadingError("fuel_csv_ambiguous", "The refueling time is occupied")
        return point
    earlier = later = None
    if incoming.value is not None:
        for item in day_readings:
            if item.value is None:
                continue
            if item.value < incoming.value:
                earlier = item.timestamp
            elif item.value > incoming.value:
                later = item.timestamp
                break
    step = timedelta(minutes=1)
    if earlier is not None and point <= earlier:
        point = earlier + step
    if later is not None and point >= later:
        point = later - step
        step = -step
    while point in occupied:
        point += step
    if (
        (earlier is not None and point <= earlier)
        or (later is not None and point >= later)
        or dt_util.as_local(point).date() != dt_util.as_local(incoming.timestamp).date()
    ):
        raise ReadingError("invalid_import", "No free time on the import date")
    return point


def _assign_csv_times(readings: list[FuelReading]) -> list[FuelReading]:
    """Reserve explicit local times before assigning missing times in odometer order."""
    zone = dt_util.get_default_time_zone()
    days: dict[date, list[FuelReading]] = defaultdict(list)
    for reading in readings:
        days[reading.timestamp.astimezone(zone).date()].append(reading)

    assigned = []
    for day in days.values():
        day.sort(key=lambda row: (row.value is None, row.value, row.liters is not None))
        placed = []
        occupied: set[datetime] = set()
        for row in day:
            if not row.time_from_csv:
                continue
            point = row.timestamp
            # Distinct purchases may share a minute in the exported format.
            while point in occupied:
                point += timedelta(seconds=1)
            if point.minute != row.timestamp.minute:
                raise ReadingError("invalid_import", "Too many purchases in one minute")
            occupied.add(point)
            insort(placed, replace(row, timestamp=point), key=attrgetter("timestamp"))
        # Reserve enough minutes for a run of untimed purchases before an explicit time.
        upper = None
        for index in range(len(day) - 1, -1, -1):
            row = day[index]
            if row.time_from_csv:
                upper = row.timestamp
            elif upper is not None and row.value is not None:
                upper -= timedelta(minutes=1)
                if upper < row.timestamp:
                    if (
                        upper.astimezone(zone).date()
                        != row.timestamp.astimezone(zone).date()
                    ):
                        raise ReadingError(
                            "invalid_import", "No free time on the import date"
                        )
                    day[index] = replace(row, timestamp=upper)
        for row in day:
            if row.time_from_csv:
                continue
            point = _import_timestamp(row, placed)
            insort(placed, replace(row, timestamp=point), key=attrgetter("timestamp"))
        assigned.extend(placed)
    return assigned


class FuelHistory(ReadingHistory[FuelReading]):
    """Provide numeric and categorical measurements for vehicle and fleet sensors."""

    def __init__(self, name: str) -> None:
        """Track the active entity IDs for links to recorded measurements."""
        super().__init__(name)
        self.entity_ids: dict[str, str] = {}

    def series(self, field: str) -> tuple[Reading | FuelGap, ...]:
        """Project one numeric field, retaining boundaries where it becomes unavailable."""
        return tuple(
            FuelGap(item.timestamp)
            if (value := getattr(item, field)) is None
            else Reading(item.timestamp, value)
            for item in self._readings
        )

    def value_at(self, field: str, timestamp: datetime) -> float | str | None:
        """Interpolate numeric values and hold the last fuel type until the next stop."""
        index = bisect_right(self._readings, timestamp, key=attrgetter("timestamp"))
        if not index:
            return None
        left = self._readings[index - 1]
        value = getattr(left, field)
        if field == "fuel_type" or index == len(self._readings) or value is None:
            return value
        right = self._readings[index]
        next_value = getattr(right, field)
        if next_value is None:
            return value
        return interpolate_ordered_value(
            (Reading(left.timestamp, value), Reading(right.timestamp, next_value)),
            timestamp,
        )


class FuelMeter(BaseMeter[FuelReading], FuelHistory):
    """Keep one vehicle's receipts and independent numeric interpolation curves."""

    @classmethod
    def _make_reading(
        cls, value: Any, timestamp: Any, fields: dict[str, Any] | None
    ) -> FuelReading:
        """Validate a purchase or an imported odometer-only starting point."""
        point = cls._normalize_timestamp(timestamp)
        odometer = cls._normalize_value(value) if value is not None else None
        fields = fields or {}
        fuel_type = fields.get("fuel_type")
        trip = fields.get("trip_distance")
        days = fields.get("days_since_last_refueling")
        if isinstance(days, bool):
            raise ReadingError("invalid_refueling", "Expected a number of days")
        if days == "":
            days = None
        full_tank = fields.get("full_tank")
        time_from_csv = fields.get("time_from_csv") is True
        if (
            fields.get("initial") is True
            and odometer is not None
            and fields.get("liters") is None
            and fields.get("amount") is None
            and full_tank is None
            and trip is None
            and days is None
            and (fuel_type is None or isinstance(fuel_type, str))
        ):
            return FuelReading(
                point, odometer, None, None, fuel_type, time_from_csv=time_from_csv
            )
        try:
            liters = cls._normalize_value(fields.get("liters"))
            amount = (
                cls._normalize_value(fields["amount"])
                if fields.get("amount") is not None
                else None
            )
            distance = cls._normalize_value(trip) if trip is not None else None
            if days is not None:
                days = cls._normalize_value(days)
        except ReadingError as err:
            raise ReadingError("invalid_refueling", "Invalid receipt values") from err
        if (
            liters <= 0
            or (odometer is None and distance is None)
            or (full_tank is not None and not isinstance(full_tank, bool))
            or (
                amount is not None
                and (
                    Decimal(str(amount)).normalize().as_tuple().exponent < -2
                    or not math.isfinite(amount / liters)
                )
            )
            or (
                fuel_type is not None
                and (
                    not isinstance(fuel_type, str)
                    or not 1 <= len(fuel_type.strip()) <= 255
                )
            )
        ):
            raise ReadingError("invalid_refueling", "Invalid receipt values")
        return FuelReading(
            point,
            odometer,
            liters,
            amount,
            fuel_type.strip() if fuel_type else None,
            trip_distance=distance,
            days_since_last_refueling=days,
            days_automatic=days is None or fields.get("days_automatic") is True,
            recorded_full_tank=full_tank,
            time_from_csv=time_from_csv,
        )

    def _make_replacement(
        self,
        original: datetime,
        value: Any,
        timestamp: Any,
        fields: dict[str, Any] | None,
    ) -> FuelReading:
        """Preserve the stored type and fuel grade when correcting an initial odometer."""
        existing = next(
            (item for item in self._readings if item.timestamp == original), None
        )
        if existing is None:
            raise ReadingError(
                "reading_not_found", "No reading exists at this timestamp"
            )
        if existing.liters is None:
            if fields:
                raise ReadingError(
                    "invalid_refueling", "An initial reading has no receipt"
                )
            fields = existing.as_dict(derived=False)
        return self._make_reading(value, timestamp, fields)

    @classmethod
    def _derive_readings(
        cls,
        readings: list[FuelReading],
        *,
        require_distance: set[datetime] | None = None,
    ) -> list[FuelReading]:
        """Calculate a single vehicle's history, retaining its initial odometer readings."""
        return cls._calculate_history(
            zip(repeat(0), readings), require_distance=require_distance
        )

    @classmethod
    def combined_readings(
        cls, histories: Iterable[Sequence[FuelReading]]
    ) -> list[FuelReading]:
        """Merge purchases while keeping each vehicle's odometer and intervals separate.

        Equal timestamps follow the order of the sources. Initial readings establish
        the local odometer baseline but are not purchases in the combined history.
        """
        sources = [zip(repeat(index), rows) for index, rows in enumerate(histories)]
        chronological = merge(*sources, key=lambda item: item[1].timestamp)
        return cls._calculate_history(chronological, combined=True)

    @staticmethod
    def _calculate_history(
        readings: Iterable[tuple[int, FuelReading]],
        *,
        require_distance: set[datetime] | None = None,
        combined: bool = False,
    ) -> list[FuelReading]:
        """Accumulate totals and averages, tracking each vehicle's purchases separately."""
        resolved = []
        odometers: dict[int, float | None] = {}
        last_refueling: dict[int, datetime] = {}
        total_days = Decimal(0)
        day_count = 0
        intervals: dict[int, _TankInterval] = defaultdict(_TankInterval)
        total_liters = Decimal(0)
        total_amount = Decimal(0)
        total_distance = Decimal(0)
        covered_liters = Decimal(0)
        covered_distance = Decimal(0)
        priced_liters = Decimal(0)
        priced_distance = Decimal(0)
        covered_amount = Decimal(0)
        for vehicle, reading in readings:
            previous = odometers.get(vehicle)
            odometers[vehicle] = reading.value
            if reading.liters is None:
                # An initial odometer reading breaks a pending group without closing it.
                intervals.pop(vehicle, None)
                if combined:
                    continue
            distance = reading.trip_distance
            if (
                distance is None
                and reading.liters is not None
                and reading.value is not None
                and previous is not None
            ):
                distance = float(Decimal(str(reading.value)) - Decimal(str(previous)))
            days = reading.days_since_last_refueling
            consumption = None
            cost_per_100km = None
            if reading.liters is not None:
                if reading.days_automatic:
                    days = reading.elapsed_days(last_refueling.get(vehicle))
                last_refueling[vehicle] = reading.timestamp
                if days is not None:
                    total_days += Decimal(str(days))
                    day_count += 1
                if (
                    distance is None
                    and require_distance
                    and reading.timestamp in require_distance
                ):
                    raise ReadingError(
                        "invalid_refueling", "A trip distance is required"
                    )
                interval = intervals[vehicle]
                liters = Decimal(str(reading.liters))
                total_liters += liters
                interval.liters += liters
                if distance is None:
                    interval.distance = None
                else:
                    kilometers = Decimal(str(distance))
                    total_distance += kilometers
                    if interval.distance is not None:
                        interval.distance += kilometers
                if reading.amount is None:
                    interval.amount = None
                else:
                    amount = Decimal(str(reading.amount))
                    total_amount += amount
                    priced_liters += liters
                    if interval.amount is not None:
                        interval.amount += amount
                if reading.full_tank:
                    del intervals[vehicle]
                else:
                    interval.indexes.append(len(resolved))
                if reading.full_tank and interval.distance:
                    consumption = float(interval.liters * 100 / interval.distance)
                    covered_liters += interval.liters
                    covered_distance += interval.distance
                    if interval.amount is not None:
                        cost_per_100km = float(
                            interval.amount * 100 / interval.distance
                        )
                        priced_distance += interval.distance
                        covered_amount += interval.amount
                    for index in interval.indexes:
                        resolved[index] = replace(
                            resolved[index],
                            consumption=consumption,
                            cost_per_100km=cost_per_100km,
                        )
            # A missing receipt price must not hide known costs of other vehicles.
            has_cost = (
                reading.amount is not None
                or reading.liters is None
                or (combined and priced_liters > 0)
            )
            item = replace(
                reading,
                value=None if combined else reading.value,
                distance=distance,
                days_since_last_refueling=days,
                average_days_since_last_refueling=(
                    float(total_days / day_count) if day_count else None
                ),
                consumption=consumption,
                cost_per_100km=cost_per_100km,
                total_liters=float(total_liters),
                total_amount=float(total_amount) if has_cost else None,
                total_distance=float(total_distance),
                average_consumption=(
                    float(covered_liters * 100 / covered_distance)
                    if covered_distance
                    else None
                ),
                average_price_per_liter=(
                    float(total_amount / priced_liters)
                    if has_cost and priced_liters
                    else None
                ),
                average_cost_per_100km=(
                    float(covered_amount * 100 / priced_distance)
                    if has_cost and priced_distance
                    else None
                ),
            )
            if not all(
                math.isfinite(value)
                for value in (
                    item.total_liters,
                    item.total_amount or 0,
                    item.total_distance,
                    item.consumption or 0,
                    item.cost_per_100km or 0,
                    item.average_consumption or 0,
                    item.average_price_per_liter or 0,
                    item.average_cost_per_100km or 0,
                )
            ):
                raise ReadingError(
                    "invalid_refueling", "Refueling totals exceed numeric range"
                )
            resolved.append(item)
        return resolved

    @classmethod
    def parse_readings(
        cls,
        items: list[dict[str, Any]],
        *,
        require_distance: bool = False,
        assign_csv_times: bool = False,
    ) -> list[FuelReading]:
        """Validate saved receipts or assign missing CSV times before deriving trips."""
        readings = [
            cls._make_reading(item.get("value"), item["timestamp"], item)
            for item in items
        ]
        if assign_csv_times:
            readings = _assign_csv_times(readings)
        return cls._derive_readings(
            validate_readings(readings),
            require_distance={item.timestamp for item in readings}
            if require_distance
            else None,
        )

    async def async_load(self) -> None:
        """Backfill missing intervals once on load, including for finalized vehicles."""
        stored = await self._store.async_load()
        if not stored:
            return
        try:
            items = stored["readings"]
            readings = self.parse_readings(items)
        except (KeyError, TypeError, ValueError):
            _LOGGER.exception("Invalid refuelings for %s", self.name)
            return
        if any(
            item.get("liters") is not None and "days_since_last_refueling" not in item
            for item in items
        ):
            stored["readings"] = [row.as_dict(derived=False) for row in readings]
            await self._store.async_save(stored)
        self._readings = readings

    def _merge_readings(
        self, items: list[dict[str, Any]]
    ) -> tuple[list[FuelReading], dict[str, int]]:
        """Fill absent inputs and apply explicit CSV intervals over automatic values."""
        incoming = self.parse_readings(items)
        by_day: dict[date, list[FuelReading]] = defaultdict(list)
        for item in self._readings:
            by_day[dt_util.as_local(item.timestamp).date()].append(item)
        merged = {item.timestamp: item for item in self._readings}
        reserved: set[datetime] = set()
        added: set[datetime] = set()
        updated = 0
        for item in incoming:
            day = dt_util.as_local(item.timestamp).date()
            day_readings = by_day[day]
            stored = _match_receipt(
                [row for row in day_readings if row.timestamp not in reserved],
                item,
                self._readings,
            )
            if stored is not None:
                reserved.add(stored.timestamp)
                missing = {
                    key: getattr(item, key)
                    for key in (
                        "value",
                        "trip_distance",
                        "amount",
                        "fuel_type",
                        "recorded_full_tank",
                    )
                    if getattr(stored, key) is None and getattr(item, key) is not None
                }
                if stored.days_automatic and not item.days_automatic:
                    missing["days_since_last_refueling"] = item.days_since_last_refueling
                    missing["days_automatic"] = False
                if missing:
                    merged[stored.timestamp] = replace(stored, **missing)
                    day_readings[day_readings.index(stored)] = merged[stored.timestamp]
                    updated += 1
                continue
            point = _import_timestamp(item, day_readings)
            # The time source only matters during this import.
            merged[point] = replace(item, timestamp=point, time_from_csv=False)
            insort(day_readings, merged[point], key=attrgetter("timestamp"))
            added.add(point)
            reserved.add(point)
        counts = {
            "added": len(added),
            "updated": updated,
            "unchanged": len(incoming) - len(added) - updated,
        }
        if not added and not updated:
            return self._readings, counts
        ordered = validate_readings(merged.values())
        return self._derive_readings(ordered, require_distance=added), counts

    async def async_import_readings(
        self, items: list[dict[str, Any]]
    ) -> dict[str, int]:
        """Merge a vehicle export, rejecting imports into a finalized vehicle."""
        async with self._lock:
            self._require_active()
            readings, counts = await self.hass.async_add_executor_job(
                self._merge_readings, items
            )
            if counts["added"] or counts["updated"]:
                # The vehicle may have been finalized while the CSV was being merged.
                self._require_active()
                await self._async_store_readings(readings)
            return counts

    async def _async_save_readings(
        self, updated: list[FuelReading], *, changed: datetime | None = None
    ) -> None:
        """Validate the submitted trip and recalculate all dependent measurements."""
        await self._async_store_readings(
            self._derive_readings(
                updated, require_distance={changed} if changed else None
            )
        )

    async def _async_store_readings(self, readings: list[FuelReading]) -> None:
        """Reject excessive hourly histories before saving or publishing any changes."""
        if history_too_long(readings):
            raise ReadingError(
                "fuel_history_too_long",
                f"Vehicle history exceeds {MAX_FUEL_HISTORY_YEARS} years",
            )
        await self._store.async_save(
            {"readings": [item.as_dict(derived=False) for item in readings]}
        )
        self._readings = readings
        self._notify_listeners()
