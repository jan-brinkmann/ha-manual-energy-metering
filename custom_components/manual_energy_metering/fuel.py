"""Store vehicle refuelings and derive their chronological measurements."""

from __future__ import annotations

import logging
import math
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from operator import attrgetter
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .interpolation import Reading, interpolate_ordered_value, validate_readings
from .meter import BaseMeter, ReadingError

_LOGGER = logging.getLogger(__name__)
FUEL_FIELDS = ("trip_distance", "liters", "amount", "fuel_type")


@dataclass(frozen=True, slots=True)
class FuelGap:
    """Mark the time a measurement became unavailable without inventing a value."""

    timestamp: datetime
    value: None = None


@dataclass(frozen=True, slots=True)
class FuelReading(Reading):
    """A fuel receipt or an initial odometer reading without a purchase."""

    liters: float | None
    amount: float | None
    fuel_type: str | None
    trip_distance: float | None = None
    distance: float | None = None
    total_liters: float = 0.0
    total_amount: float = 0.0
    total_distance: float = 0.0
    average_consumption: float | None = None
    average_price_per_liter: float | None = None
    average_cost_per_100km: float | None = None

    @property
    def consumption(self) -> float | None:
        """Return liters per 100 km when a positive distance is available."""
        if self.liters is None or not self.distance:
            return None
        return self.liters / self.distance * 100

    @property
    def price_per_liter(self) -> float | None:
        """Return the effective price in euros per liter for a purchase."""
        if self.liters is None or self.amount is None:
            return None
        return self.amount / self.liters

    @property
    def cost_per_100km(self) -> float | None:
        """Return the receipt cost per 100 km when a positive distance is available."""
        if self.amount is None or not self.distance:
            return None
        return self.amount / self.distance * 100

    def as_dict(self, *, derived: bool = True) -> dict[str, Any]:
        """Serialize the original inputs and optionally the calculated measurements."""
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
            )
        return data


class FuelMeter(BaseMeter[FuelReading]):
    """Keep one vehicle's receipts and independent numeric interpolation curves."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, name: str) -> None:
        """Track the active entity IDs for links to the vehicle's history."""
        super().__init__(hass, entry, name)
        self.entity_ids: dict[str, str] = {}

    @classmethod
    def _make_reading(
        cls, value: Any, timestamp: Any, fields: dict[str, Any] | None
    ) -> FuelReading:
        """Validate a purchase or an imported odometer-only starting point."""
        point = cls._normalize_timestamp(timestamp)
        odometer = cls._normalize_value(value)
        fields = fields or {}
        fuel_type = fields.get("fuel_type")
        trip = fields.get("trip_distance")
        if (
            fields.get("initial") is True
            and fields.get("liters") is None
            and fields.get("amount") is None
            and trip is None
            and (fuel_type is None or isinstance(fuel_type, str))
        ):
            return FuelReading(point, odometer, None, None, fuel_type)
        try:
            liters = cls._normalize_value(fields.get("liters"))
            amount = cls._normalize_value(fields.get("amount"))
            distance = cls._normalize_value(trip) if trip is not None else None
        except ReadingError as err:
            raise ReadingError("invalid_refueling", "Invalid receipt values") from err
        if (
            liters <= 0
            or Decimal(str(amount)).normalize().as_tuple().exponent < -2
            or not isinstance(fuel_type, str)
            or not 1 <= len(fuel_type.strip()) <= 255
            or not math.isfinite(amount / liters)
        ):
            raise ReadingError("invalid_refueling", "Invalid receipt values")
        return FuelReading(
            point, odometer, liters, amount, fuel_type.strip(), trip_distance=distance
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

    @staticmethod
    def _derive_readings(readings: list[FuelReading]) -> list[FuelReading]:
        """Rebuild trip distances, running totals and weighted consumption and prices."""
        resolved = []
        total_liters = Decimal(0)
        total_amount = Decimal(0)
        total_distance = Decimal(0)
        covered_liters = Decimal(0)
        covered_amount = Decimal(0)
        for reading in readings:
            distance = reading.trip_distance
            if distance is None and resolved and reading.liters is not None:
                distance = float(
                    Decimal(str(reading.value)) - Decimal(str(resolved[-1].value))
                )
            if reading.liters is not None and reading.amount is not None:
                liters = Decimal(str(reading.liters))
                amount = Decimal(str(reading.amount))
                total_liters += liters
                total_amount += amount
                if distance is not None and distance > 0:
                    total_distance += Decimal(str(distance))
                    covered_liters += liters
                    covered_amount += amount
            item = replace(
                reading,
                distance=distance,
                total_liters=float(total_liters),
                total_amount=float(total_amount),
                total_distance=float(total_distance),
                average_consumption=(
                    float(covered_liters * 100 / total_distance)
                    if total_distance
                    else None
                ),
                average_price_per_liter=(
                    float(total_amount / total_liters) if total_liters else None
                ),
                average_cost_per_100km=(
                    float(covered_amount * 100 / total_distance)
                    if total_distance
                    else None
                ),
            )
            if not all(
                math.isfinite(value)
                for value in (
                    item.total_liters,
                    item.total_amount,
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
    def parse_readings(cls, items: list[dict[str, Any]]) -> list[FuelReading]:
        """Validate a complete import or stored timeline and recompute all derived values."""
        readings = [
            cls._make_reading(item["value"], item["timestamp"], item) for item in items
        ]
        return cls._derive_readings(validate_readings(readings))

    async def async_load(self) -> None:
        """Restore original receipts and derive their chronological measurements."""
        stored = await self._store.async_load()
        if not stored:
            return
        try:
            self._readings = self.parse_readings(stored["readings"])
        except (KeyError, TypeError, ValueError):
            _LOGGER.exception("Invalid refuelings for %s", self.name)

    async def async_import_readings(self, items: list[dict[str, Any]]) -> None:
        """Initialize an empty vehicle with a single atomic write of validated receipts."""
        async with self._lock:
            if self._readings:
                raise ReadingError("invalid_import", "Vehicle already has readings")
            await self._async_store_readings(self.parse_readings(items))

    async def _async_save_readings(self, updated: list[FuelReading]) -> None:
        """Recalculate all dependent measurements after a reading change."""
        await self._async_store_readings(self._derive_readings(updated))

    async def _async_store_readings(self, readings: list[FuelReading]) -> None:
        """Commit a complete timeline before publishing any changes to sensors."""
        await self._store.async_save(
            {"readings": [item.as_dict(derived=False) for item in readings]}
        )
        self._readings = readings
        self._notify_listeners()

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
