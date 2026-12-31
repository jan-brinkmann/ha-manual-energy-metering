"""Runtime model and storage for Manual Energy Metering."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from itertools import batched
from typing import Any, Generic, TypeVar

from homeassistant.components.energy.data import async_get_manager
from homeassistant.components.recorder.const import DOMAIN as RECORDER_DOMAIN
from homeassistant.components.recorder.db_schema import Statistics
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_list_statistic_ids
from homeassistant.components.recorder.tasks import PurgeEntitiesTask, RecorderTask
from homeassistant.components.recorder.util import get_instance, session_scope
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FINALIZED,
    CONF_METER_ID,
    CONF_METER_TYPE,
    CONF_UNIT,
    DOMAIN,
    METER_TYPE_GAS,
    SECONDARY_UNIT_ID_SUFFIXES,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
    UNIT_CUBIC_METERS,
    UNIT_KWH,
    UNIT_LITERS,
)
from .csv_transfer import (
    CsvTransferError,
    GasConversion,
    convert_meter_value,
    csv_unit_options,
    meter_unit_class,
)
from .energy_migration import energy_source_update
from .entity_statistics import ManageEntityStatistics, ReplaceEntityStatistics
from .interpolation import (
    DEFAULT_STATISTICS_ABS_TOLERANCE,
    DuplicateTimestampError,
    HourlyConsumption,
    Reading,
    changed_hourly_statistics,
    hourly_consumption,
    interpolate_ordered_value,
    remove_reading,
    replace_reading,
    upsert_reading,
    validate_readings,
)

_LOGGER = logging.getLogger(__name__)
_DELETE_BATCH_SIZE = 500
_STATISTICS_BATCH_SIZE = 1000


@dataclass(frozen=True, slots=True)
class _StatisticsBatch:
    """Share one batch of UTC hours across units until recorder consumes it."""

    metadata: StatisticMetaData
    hours: tuple[HourlyConsumption, ...]
    factor: float | None
    state_baseline: float | None = None

    def __iter__(self) -> Iterator[StatisticData]:
        """Yield dashboard sums with hourly or register values for the History graph."""
        for hour in self.hours:
            if self.factor is not None:
                total = hour.cumulative * self.factor
                state = (
                    hour.consumption
                    if self.state_baseline is None
                    else hour.cumulative + self.state_baseline
                ) * self.factor
                if math.isfinite(total) and (
                    math.isfinite(state) or self.state_baseline is not None
                ):
                    yield StatisticData(
                        start=hour.start,
                        state=state if math.isfinite(state) else None,
                        sum=total,
                    )
                    continue
            yield StatisticData(start=hour.start)


# Home Assistant exposes upserts, but no public API for deleting selected
# external-statistic hours. Queue this targeted delete with recorder imports.
@dataclass(slots=True)
class _DeleteStatisticsRowsTask(RecorderTask):
    """Delete selected external-statistic hours in the recorder thread."""

    statistic_id: str
    starts: tuple[datetime, ...]

    def run(self, instance: Any) -> None:
        """Delete only rows with the supplied exact hour timestamps."""
        with session_scope(session=instance.get_session()) as session:
            metadata = instance.statistics_meta_manager.get_many(
                session, statistic_ids={self.statistic_id}
            )
            if self.statistic_id not in metadata:
                return
            metadata_id = metadata[self.statistic_id][0]
            timestamps = [start.timestamp() for start in self.starts]
            for offset in range(0, len(timestamps), _DELETE_BATCH_SIZE):
                batch = timestamps[offset : offset + _DELETE_BATCH_SIZE]
                session.query(Statistics).filter(
                    Statistics.metadata_id == metadata_id,
                    Statistics.start_ts.in_(batch),
                ).delete(synchronize_session=False)


class ReadingError(ValueError):
    """A user-facing invalid reading error."""

    def __init__(self, translation_key: str, message: str) -> None:
        """Initialize an invalid reading error."""
        super().__init__(message)
        self.translation_key = translation_key


_ReadingT = TypeVar("_ReadingT", bound=Reading[float | None])


class ReadingHistory(Generic[_ReadingT]):
    """Keep a chronological series and notify its sensors when it changes."""

    def __init__(self, name: str) -> None:
        """Start with an empty timeline and no listeners."""
        self.name = name
        self._readings: list[_ReadingT] = []
        self._listeners: set[Callable[[], None]] = set()

    @property
    def readings(self) -> tuple[_ReadingT, ...]:
        """Return an immutable snapshot of readings."""
        return tuple(self._readings)

    @property
    def latest_reading(self) -> _ReadingT | None:
        """Return the chronologically latest reading."""
        return self._readings[-1] if self._readings else None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Register an update listener."""
        self._listeners.add(listener)

        @callback
        def remove_listener() -> None:
            """Unregister the listener created by the enclosing call."""
            self._listeners.discard(listener)

        return remove_listener

    def _notify_listeners(self) -> None:
        """Notify all sensors after a history change."""
        for listener in tuple(self._listeners):
            try:
                listener()
            except Exception:
                _LOGGER.exception("Could not notify a reading listener for %s", self.name)


class BaseMeter(ReadingHistory[_ReadingT]):
    """Own a timestamped reading timeline, its persistent store and write lock."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, name: str
    ) -> None:
        """Initialize the shared reading store."""
        super().__init__(name)
        self.hass = hass
        self.entry = entry
        self.meter_id: str = entry.data[CONF_METER_ID]
        self.meter_type: str = entry.data[CONF_METER_TYPE]
        self.unit: str = entry.data[CONF_UNIT]
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{self.meter_id}"
        )
        self._lock = asyncio.Lock()

    async def async_wait_for_pending_writes(self) -> None:
        """Let in-flight reading and option writes finish before a reload."""
        async with self._lock:
            return

    def _require_active(self) -> None:
        """Check write permission under the lock. Vehicles always allow edits."""

    async def async_add_reading(
        self, value: Any, timestamp: Any, *, fields: dict[str, Any] | None = None
    ) -> _ReadingT:
        """Insert or correct a reading, returning the saved values."""
        reading = self._make_reading(value, timestamp, fields)

        async with self._lock:
            self._require_active()
            try:
                updated = upsert_reading(self._readings, reading)
            except ValueError as err:
                raise ReadingError("non_monotonic", str(err)) from err
            await self._async_save_readings(updated, changed=reading.timestamp)

            return self._saved_reading(reading.timestamp)

    async def async_update_reading(
        self, original_timestamp: Any, value: Any, timestamp: Any, *,
        fields: dict[str, Any] | None = None,
    ) -> _ReadingT:
        """Atomically update one existing reading."""
        original = self._normalize_timestamp(original_timestamp)

        async with self._lock:
            reading = self._make_replacement(original, value, timestamp, fields)
            self._require_active()
            try:
                updated, _ = replace_reading(
                    self._readings, original, reading
                )
            except KeyError as err:
                raise ReadingError(
                    "reading_not_found", "No reading exists at this timestamp"
                ) from err
            except DuplicateTimestampError as err:
                raise ReadingError(
                    "timestamp_exists",
                    "Another reading already exists at the selected timestamp",
                ) from err
            except ValueError as err:
                raise ReadingError("non_monotonic", str(err)) from err
            await self._async_save_readings(updated, changed=reading.timestamp)

            return self._saved_reading(reading.timestamp)

    async def async_delete_reading(self, timestamp: Any) -> _ReadingT:
        """Delete one reading at an exact timestamp."""
        normalized_timestamp = self._normalize_timestamp(timestamp)

        async with self._lock:
            self._require_active()
            try:
                updated, deleted = remove_reading(
                    self._readings, normalized_timestamp
                )
            except KeyError as err:
                raise ReadingError(
                    "reading_not_found", "No reading exists at this timestamp"
                ) from err
            await self._async_save_readings(updated)

        return deleted

    def _saved_reading(self, timestamp: datetime) -> _ReadingT:
        """Return the committed reading, including any values derived during the write."""
        return next(item for item in self._readings if item.timestamp == timestamp)

    def _make_reading(
        self, value: Any, timestamp: Any, fields: dict[str, Any] | None
    ) -> _ReadingT:
        """Validate input for a single reading before modifying the timeline."""
        raise NotImplementedError

    def _make_replacement(
        self, original: datetime, value: Any, timestamp: Any, fields: dict[str, Any] | None
    ) -> _ReadingT:
        """Validate an edit under the write lock, using the original reading if needed."""
        return self._make_reading(value, timestamp, fields)

    async def _async_save_readings(
        self, updated: list[_ReadingT], *, changed: datetime | None = None
    ) -> None:
        """Persist a timeline with the timestamp of any added or edited reading."""
        raise NotImplementedError

    @staticmethod
    def _normalize_timestamp(value: Any) -> datetime:
        """Parse a timestamp and interpret naive values in the HA timezone."""
        if isinstance(value, datetime):
            timestamp = value
        elif isinstance(value, str):
            timestamp = dt_util.parse_datetime(value)
            if timestamp is None:
                raise ReadingError("invalid_timestamp", "Invalid date and time")
        else:
            raise ReadingError("invalid_timestamp", "Invalid date and time")

        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            timestamp = timestamp.replace(tzinfo=dt_util.get_default_time_zone())
        return dt_util.as_utc(timestamp)

    @staticmethod
    def _normalize_value(value: Any) -> float:
        """Return a finite non-negative meter value."""
        try:
            normalized = float(value)
        except (TypeError, ValueError, OverflowError) as err:
            raise ReadingError(
                "invalid_value", "The meter reading is not a number"
            ) from err
        if not math.isfinite(normalized) or normalized < 0:
            raise ReadingError(
                "invalid_value", "The meter reading must be finite and non-negative"
            )
        return normalized


class ManualEnergyMetering(BaseMeter[Reading]):
    """Hold one manual meter's readings and Energy Dashboard statistics."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, name: str) -> None:
        """Initialize a utility meter and its optional unit conversions."""
        super().__init__(hass, entry, name)
        self.gas_conversion = (
            GasConversion.from_input(entry.data)
            if self.meter_type == METER_TYPE_GAS
            else None
        )
        self._statistics_baseline: float | None = None
        self._statistics_excluded_hours: set[datetime] = set()
        self._statistics_import_source: str | None = None
        self._history_entities: dict[str, str] = {}
        self._ready_history_entities: dict[str, str] = {}
        self._dashboard_entity_ids: dict[str, set[str]] = {}
        self._cumulative_entity_id: str | None = None
        self.recorded_cumulative_entity_id: str | None = None
        self._cumulative_needs_rebuild = False
        self.available_secondary_units = csv_unit_options(
            self.meter_type,
            self.unit,
            allow_gas_conversion=self.gas_conversion is not None,
        )[1:]
        self._secondary_statistics: dict[str, bool] = {}
        self.async_update_secondary_sensor: (
            Callable[[str, bool], Awaitable[None]] | None
        ) = None

    @property
    def finalized(self) -> bool:
        """Read the current entry setting, including changes pending a reload."""
        return self.entry.data.get(CONF_FINALIZED, False)

    def _require_active(self) -> None:
        """Raise ReadingError before changing readings or adding a secondary unit."""
        if self.finalized:
            raise ReadingError(
                "meter_finalized", "This meter has been finalized."
            )

    @property
    def statistic_id(self) -> str:
        """Return the external statistic ID exposed to the Energy Dashboard."""
        return f"{DOMAIN}:{self.meter_id}"

    @property
    def cumulative_sensor_id(self) -> str:
        """Return the unique registry ID of the optional cumulative sensor."""
        return f"{self.meter_id}_cumulative_consumption"

    @property
    def cumulative_statistic_id(self) -> str:
        """Return the external history ID that uses only dated reading data."""
        return f"{DOMAIN}:{self.cumulative_sensor_id}"

    @property
    def cumulative_entity_id(self) -> str | None:
        """Return the enabled cumulative sensor that supplies the external link."""
        return self._cumulative_entity_id

    @property
    def converted_statistic_id(self) -> str:
        """Return the stable external statistic ID reserved for converted gas."""
        return f"{self.statistic_id}_converted"

    @property
    def converted_statistics_unit(self) -> str | None:
        """Return the unit formerly offered by the single gas conversion toggle."""
        if self.gas_conversion is None:
            return None
        return UNIT_KWH if self.unit_class == "volume" else UNIT_LITERS

    @property
    def converted_statistics_enabled(self) -> bool:
        """Return the legacy gas toggle's current state."""
        return self.converted_statistics_unit in self.secondary_units

    @property
    def secondary_units(self) -> tuple[str, ...]:
        """Return enabled secondary units in the order used by the panel."""
        return tuple(
            unit for unit in self.available_secondary_units
            if self._secondary_statistics.get(unit)
        )

    @property
    def disabled_secondary_units(self) -> tuple[str, ...]:
        """Return previously selected units whose derived state must be removed."""
        return tuple(
            unit for unit, enabled in self._secondary_statistics.items() if not enabled
        )

    def secondary_statistic_id(self, unit: str) -> str:
        """Return a case-safe statistic ID, preserving the original gas ID."""
        if unit == self.converted_statistics_unit:
            return self.converted_statistic_id
        suffix = SECONDARY_UNIT_ID_SUFFIXES.get(unit, unit.lower())
        return f"{self.statistic_id}_secondary_{suffix.replace('³', '3')}"

    def secondary_sensor_id(self, unit: str) -> str:
        """Return the registry unique ID for the secondary sensor."""
        return self.secondary_statistic_id(unit).split(":", 1)[1]

    @property
    def unit_class(self) -> str:
        """Return the recorder unit class for the configured meter unit."""
        return meter_unit_class(self.unit)

    @property
    def statistics_baseline(self) -> float:
        """Return the fixed baseline used by the cumulative statistic."""
        return self._statistics_baseline or 0.0

    @property
    def excluded_statistics_hours(self) -> frozenset[datetime]:
        """Return imported hours that must remain absent from the statistic."""
        return frozenset(self._statistics_excluded_hours)

    @property
    def statistics_import_source(self) -> str | None:
        """Return the original statistic ID for a version 2 import."""
        return self._statistics_import_source

    def value_at(self, timestamp: datetime) -> float | None:
        """Return the linearly interpolated reading at a timestamp."""
        return interpolate_ordered_value(self._readings, timestamp)

    def cumulative_consumption_at(self, timestamp: datetime) -> float | None:
        """Return consumption at the given time since the earliest stored reading."""
        value = self.value_at(timestamp)
        return None if value is None else value - self._readings[0].value

    def is_interpolating_at(self, timestamp: datetime) -> bool:
        """Return whether the timestamp lies between the first and last readings."""
        return bool(
            self._readings
            and self._readings[0].timestamp < timestamp < self._readings[-1].timestamp
        )

    def convert_register(self, value: float, unit: str) -> float | None:
        """Convert an absolute reading, returning None if it cannot be represented."""
        try:
            return convert_meter_value(
                value, self.meter_type, self.unit, unit,
                gas_conversion=self.gas_conversion,
            )
        except CsvTransferError:
            # The absolute register can overflow even when its differences fit.
            return None

    async def async_load(self) -> None:
        """Load readings and attempt to restore current or legacy secondary statistics."""
        stored = await self._store.async_load()
        if not stored:
            return

        loaded: list[Reading] = []
        for item in stored.get("readings", []):
            timestamp = dt_util.parse_datetime(item.get("timestamp", ""))
            if timestamp is None:
                continue
            loaded.append(Reading(dt_util.as_utc(timestamp), float(item["value"])))

        try:
            self._readings = validate_readings(loaded)
        except ValueError:
            # Do not make Home Assistant fail to start because of a manually edited
            # storage file. New writes will replace the invalid data.
            self._readings = []

        stored_baseline = stored.get("statistics_baseline")
        try:
            baseline = (
                float(stored_baseline) if stored_baseline is not None else None
            )
        except (TypeError, ValueError):
            baseline = None
        if baseline is None or not math.isfinite(baseline):
            baseline = self._readings[0].value if self._readings else None
        self._statistics_baseline = baseline

        excluded_hours: set[datetime] = set()
        for value in stored.get("statistics_excluded_hours", []):
            timestamp = dt_util.parse_datetime(value)
            if timestamp is None:
                continue
            timestamp = dt_util.as_utc(timestamp)
            if timestamp.minute or timestamp.second or timestamp.microsecond:
                continue
            excluded_hours.add(timestamp)
        self._statistics_excluded_hours = excluded_hours
        source = stored.get("statistics_import_source")
        self._statistics_import_source = (
            source.strip() if isinstance(source, str) and source.strip() else None
        )
        saved_ids = stored.get("dashboard_entity_ids")
        if isinstance(saved_ids, dict):
            self._dashboard_entity_ids = {
                unit: {
                    entity_id
                    for entity_id in entity_ids
                    if isinstance(entity_id, str)
                    and entity_id.startswith("sensor.")
                    and valid_entity_id(entity_id)
                }
                for unit, entity_ids in saved_ids.items()
                if unit in (self.unit, *self.available_secondary_units)
                and isinstance(entity_ids, list)
            }
        try:
            await self._async_restore_secondary_statistics(stored)
        except Exception:
            _LOGGER.exception("Could not restore secondary statistics for %s", self.name)

    async def _async_restore_secondary_statistics(self, stored: dict[str, Any]) -> None:
        """Restore selections and reconcile missing, outdated, or removed statistics."""
        legacy_unit = self.converted_statistics_unit
        migrate_legacy = (
            "secondary_statistics" not in stored
            and "converted_statistics" in stored
            and legacy_unit is not None
        )
        if migrate_legacy:
            assert legacy_unit is not None
            saved_conversion = stored["converted_statistics"]
            self._secondary_statistics = {legacy_unit: saved_conversion is not None}
        else:
            saved_conversion = stored.get("gas_conversion")
            selections = stored.get("secondary_statistics", {})
            if isinstance(selections, dict):
                self._secondary_statistics = {
                    unit: selected
                    for unit, selected in selections.items()
                    if unit in self.available_secondary_units
                    and isinstance(selected, bool)
                }

        existing_ids: set[str] = set()
        active_units = self.secondary_units
        if active_units:
            existing_ids = {
                item["statistic_id"]
                for item in await async_list_statistic_ids(
                    self.hass,
                    {self.secondary_statistic_id(unit) for unit in active_units},
                )
            }
        factors_changed = (
            self.gas_conversion is not None
            and saved_conversion != self.gas_conversion.as_input()
        )
        rebuild = tuple(
            unit
            for unit in active_units
            if self.secondary_statistic_id(unit) not in existing_ids
            or (factors_changed and meter_unit_class(unit) != self.unit_class)
        )
        if rebuild:
            batches = await self.hass.async_add_executor_job(
                partial(self._build_secondary_statistics, allow_unavailable=True),
                rebuild,
            )
            self._async_publish_batches(batches)
        disabled_units = self.disabled_secondary_units
        if disabled_units:
            # Repeat saved removals if shutdown interrupted the recorder.
            get_instance(self.hass).async_clear_statistics(
                [self.secondary_statistic_id(unit) for unit in disabled_units]
            )
        if migrate_legacy or (factors_changed and active_units):
            await self._async_store_state(
                self._readings,
                self._statistics_baseline,
                self._statistics_excluded_hours,
                self._statistics_import_source,
                self._secondary_statistics,
            )

    async def async_set_converted_statistics(self, enabled: bool) -> None:
        """Apply a request from the legacy single gas conversion toggle."""
        if (unit := self.converted_statistics_unit) is None:
            raise ReadingError(
                "not_gas_meter", "Converted statistics are only available for gas."
            )
        await self.async_set_secondary_unit(unit, enabled)

    async def async_set_secondary_unit(self, unit: str, enabled: bool) -> None:
        """Add or remove a secondary unit, rejecting additions after finalization."""
        if unit not in self.available_secondary_units:
            raise ReadingError(
                "invalid_secondary_unit", "Invalid secondary meter unit."
            )
        async with self._lock:
            if enabled:
                self._require_active()
            if self._secondary_statistics.get(unit, False) == enabled:
                if self.async_update_secondary_sensor is not None:
                    await self.async_update_secondary_sensor(unit, enabled)
                return

            batches = (
                await self.hass.async_add_executor_job(
                    self._build_secondary_statistics, (unit,)
                )
                if enabled
                else []
            )
            selections = {**self._secondary_statistics, unit: enabled}
            await self._async_store_state(
                self._readings,
                self._statistics_baseline,
                self._statistics_excluded_hours,
                self._statistics_import_source,
                selections,
            )
            self._secondary_statistics = selections
            if enabled:
                self._async_publish_batches(batches)
            else:
                get_instance(self.hass).async_clear_statistics(
                    [self.secondary_statistic_id(unit)]
                )
            if self.async_update_secondary_sensor is not None:
                await self.async_update_secondary_sensor(unit, enabled)

    def energy_statistic_id(self, unit: str) -> str:
        """Prefer the entity's dated statistics after the recorder has backfilled them."""
        return self._ready_history_entities.get(unit) or self._legacy_dashboard_id(unit)

    def _legacy_dashboard_id(self, unit: str) -> str:
        """Return the persistent external source for a register unit."""
        return (
            self.statistic_id if unit == self.unit else self.secondary_statistic_id(unit)
        )

    def _dashboard_source_entities(
        self, unit: str, entity_id: str, previous_id: str | None
    ) -> set[str]:
        """Find known IDs that have not been reassigned to an unrelated sensor."""
        registry = er.async_get(self.hass)
        candidates = self._dashboard_entity_ids.get(unit, set()) | {entity_id}
        if previous_id is not None:
            candidates.add(previous_id)
        return {
            candidate
            for candidate in candidates
            if candidate == entity_id or registry.async_get(candidate) is None
        }

    async def async_migrate_dashboard_source(
        self, unit: str, entity_id: str, previous_id: str | None
    ) -> None:
        """Remember IDs before switching dashboard preferences to an active entity."""
        manager = await async_get_manager(self.hass)
        legacy_id = self._legacy_dashboard_id(unit)
        async with self._lock:
            state = self.hass.states.get(entity_id)
            if (
                self._ready_history_entities.get(unit) != entity_id
                or state is None
                or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            ):
                return
            candidates = self._dashboard_source_entities(unit, entity_id, previous_id)
            old_ids = (candidates - {entity_id}) | {legacy_id}
            if not (
                energy_source_update(manager.data, old_ids, entity_id)
                or energy_source_update(manager.data, {entity_id}, legacy_id)
            ):
                return
            known_ids = self._dashboard_entity_ids.get(unit, set())
            if not candidates <= known_ids:
                self._dashboard_entity_ids[unit] = known_ids | candidates
                try:
                    await self._async_store_state(
                        self._readings,
                        self._statistics_baseline,
                        self._statistics_excluded_hours,
                        self._statistics_import_source,
                        self._secondary_statistics,
                    )
                except BaseException:
                    self._dashboard_entity_ids[unit] = known_ids
                    raise

        # Preferences may have changed while the meter's ID mapping was saved.
        if self._ready_history_entities.get(unit) == entity_id and (
            update := energy_source_update(manager.data, old_ids, entity_id)
        ):
            await manager.async_update(update)

    async def async_restore_dashboard_source(
        self, unit: str, entity_id: str, previous_id: str | None = None
    ) -> None:
        """Restore the legacy dashboard source for a disabled or excluded entity."""
        try:
            manager = await async_get_manager(self.hass)
            candidates = self._dashboard_source_entities(unit, entity_id, previous_id)
            if update := energy_source_update(
                manager.data, candidates, self._legacy_dashboard_id(unit)
            ):
                await manager.async_update(update)
        except Exception:
            _LOGGER.exception("Could not restore the dashboard source for %s", entity_id)

    @callback
    def async_attach_entity_history(self, unit: str, entity_id: str) -> bool:
        """Take ownership of the sensor's statistics before its first state write."""
        if not self._async_manage_entity_history(entity_id):
            return False
        self._history_entities[unit] = entity_id
        return True

    @callback
    def _async_manage_entity_history(self, entity_id: str) -> bool:
        """Suppress live-state compilation for a History sensor that Recorder includes."""
        recorder = get_instance(self.hass)
        if recorder.entity_filter is not None and not recorder.entity_filter(entity_id):
            return False
        recorder.queue_task(ManageEntityStatistics(entity_id, True))
        return True

    @callback
    def async_detach_entity_history(self, unit: str, entity_id: str) -> None:
        """Release the unloaded entity without interrupting its legacy statistic."""
        if self._history_entities.get(unit) == entity_id:
            self._history_entities.pop(unit)
            self._ready_history_entities.pop(unit, None)
        get_instance(self.hass).queue_task(ManageEntityStatistics(entity_id, False))

    @callback
    def async_clear_entity_history(self, entity_id: str) -> None:
        """Clear the dated statistics of a deselected secondary sensor."""
        get_instance(self.hass).async_clear_statistics([entity_id])

    async def async_backfill_entity_history(self, unit: str, entity_id: str) -> bool:
        """Rebuild the entity's dated history and report whether it is ready to use."""
        completion = self.hass.loop.create_future()

        @callback
        def finish(success: bool) -> None:
            """Resolve the recorder result unless the entity has been unloaded."""
            if not completion.done():
                completion.set_result(success)

        async with self._lock:
            batches = await self.hass.async_add_executor_job(
                partial(self._build_secondary_statistics, allow_unavailable=True), (unit,)
            )
            if self._history_entities.get(unit) != entity_id:
                return False
            native_batches = tuple(
                self._entity_statistics_batch(batch, entity_id) for batch in batches
            )
            get_instance(self.hass).queue_task(
                ReplaceEntityStatistics(
                    self._entity_statistics_metadata(unit, entity_id),
                    self._statistics_metadata(unit)["statistic_id"],
                    native_batches,
                    finish,
                )
            )
        if not await completion or self._history_entities.get(unit) != entity_id:
            return False

        self._ready_history_entities[unit] = entity_id
        self.async_discard_state_history(entity_id, dt_util.utcnow())
        return True

    async def async_start_cumulative_history(self, entity_id: str) -> None:
        """Rebuild the enabled sensor's history from the stored readings."""
        async with self._lock:
            hours = await self.hass.async_add_executor_job(
                self._cumulative_hours,
                self._readings,
                self._statistics_excluded_hours,
            )
            self._cumulative_entity_id = entity_id
            self.recorded_cumulative_entity_id = (
                entity_id if self._async_manage_entity_history(entity_id) else None
            )
            self._async_clear_cumulative_history()
            self._async_publish_cumulative_statistics(hours)
            self._cumulative_needs_rebuild = False

    @callback
    def async_stop_cumulative_history(self) -> None:
        """Stop publishing cumulative updates when the sensor unloads."""
        if self.recorded_cumulative_entity_id is not None:
            get_instance(self.hass).queue_task(
                ManageEntityStatistics(self.recorded_cumulative_entity_id, False)
            )
        self.recorded_cumulative_entity_id = None
        self._cumulative_entity_id = None

    @callback
    def async_discard_state_history(
        self, entity_id: str, last_updated: datetime
    ) -> None:
        """Remove a meter's live changes so History can display its dated statistics."""
        # Recorder commits the state change before running the targeted purge.
        get_instance(self.hass).queue_task(
            PurgeEntitiesTask(
                (entity_id,).__contains__, last_updated + timedelta(microseconds=1)
            )
        )

    @callback
    def _async_clear_cumulative_history(self) -> None:
        """Clear the external series and the entity series when it is recorded."""
        statistic_ids = [self.cumulative_statistic_id]
        if self.recorded_cumulative_entity_id is not None:
            statistic_ids.append(self.recorded_cumulative_entity_id)
        get_instance(self.hass).async_clear_statistics(statistic_ids)

    @staticmethod
    def _cumulative_hours(
        readings: list[Reading],
        excluded_hours: set[datetime],
        previous: list[Reading] | None = None,
    ) -> tuple[tuple[HourlyConsumption, ...], ...]:
        """Build changed cumulative hours, rebuilding when the zero point changes."""
        if previous and readings and previous[0].value == readings[0].value:
            hours: Iterable[HourlyConsumption] = changed_hourly_statistics(
                previous, readings, readings[0].value, absolute_tolerance=0.0
            ).upsert
        else:
            hours = hourly_consumption(readings)
        return tuple(
            batched(
                (hour for hour in hours if hour.start not in excluded_hours),
                _STATISTICS_BATCH_SIZE,
            )
        )

    @callback
    def _async_publish_cumulative_statistics(
        self, chunks: tuple[tuple[HourlyConsumption, ...], ...]
    ) -> None:
        """Queue matching statistics for the entity picker and the dated-only link."""
        external_metadata = self._statistics_metadata(self.unit)
        external_metadata["statistic_id"] = self.cumulative_statistic_id
        external_metadata["name"] = f"{self.name} (cumulative consumption)"
        sources = [external_metadata]
        if (entity_id := self.recorded_cumulative_entity_id) is not None:
            entity_metadata = external_metadata.copy()
            entity_metadata.update(
                statistic_id=entity_id, source=RECORDER_DOMAIN, name=None
            )
            sources.insert(0, entity_metadata)
        self._async_publish_batches(
            [
                _StatisticsBatch(source, chunk, 1.0, state_baseline=0.0)
                for chunk in chunks
                for source in sources
            ]
        )

    def _build_secondary_statistics(
        self, units: tuple[str, ...], *, allow_unavailable: bool = False
    ) -> list[_StatisticsBatch]:
        """Rebuild each unit in one transaction, including empty histories."""
        buckets = tuple(
            bucket
            for bucket in hourly_consumption(self._readings, self._statistics_baseline)
            if bucket.start not in self._statistics_excluded_hours
        )
        # A partial rebuild must not look complete when restoring by statistic ID.
        return self._statistics_batches(
            (buckets,), units, allow_unavailable=allow_unavailable
        )

    def _make_reading(
        self, value: Any, timestamp: Any, fields: dict[str, Any] | None
    ) -> Reading:
        """Validate a scalar reading and reject vehicle fields on a utility meter."""
        if fields:
            raise ReadingError("invalid_refueling", "Select a vehicle for refueling")
        return Reading(self._normalize_timestamp(timestamp), self._normalize_value(value))

    async def async_import_readings(
        self,
        items: list[dict[str, Any]],
        statistics_import: dict[str, Any] | None = None,
    ) -> None:
        """Initialize an empty, active meter with a validated set of readings."""
        imported = [
            Reading(
                timestamp=self._normalize_timestamp(item.get("timestamp")),
                value=self._normalize_value(item.get("value")),
            )
            for item in items
        ]
        try:
            imported = validate_readings(imported)
        except ValueError as err:
            raise ReadingError("invalid_import", str(err)) from err

        async with self._lock:
            self._require_active()
            if self._readings:
                raise ReadingError(
                    "invalid_import",
                    "CSV readings can only initialize an empty meter",
                )
            excluded_hours: set[datetime] | None = None
            source: str | None = None
            if statistics_import is not None:
                source_value = statistics_import.get("source_statistic_id")
                if not isinstance(source_value, str) or not source_value.strip():
                    raise ReadingError(
                        "invalid_import", "Missing source statistic ID"
                    )
                source = source_value.strip()
                excluded_hours = set()
                for value in statistics_import.get("excluded_hour_starts", []):
                    timestamp = self._normalize_timestamp(value)
                    if (
                        timestamp.minute
                        or timestamp.second
                        or timestamp.microsecond
                    ):
                        raise ReadingError(
                            "invalid_import",
                            "Excluded statistics hours must start on the hour",
                        )
                    excluded_hours.add(timestamp)
            await self._async_save_readings(
                imported,
                imported_excluded_hours=excluded_hours,
                imported_statistics_source=source,
            )

    async def _async_save_readings(
        self,
        updated: list[Reading],
        *,
        changed: datetime | None = None,
        imported_excluded_hours: set[datetime] | None = None,
        imported_statistics_source: str | None = None,
    ) -> None:
        """Commit and publish the primary reading before updating optional statistics."""
        previous = self._readings
        baseline = self._statistics_baseline
        if len(self._readings) < 2:
            baseline = updated[0].value if updated else None
        elif baseline is None:
            baseline = self._readings[0].value
        excluded_hours, delete_starts, batches = await self.hass.async_add_executor_job(
            self._prepare_reading_statistics, updated, baseline, imported_excluded_hours
        )

        stored_baseline = baseline
        if len(updated) < 2:
            stored_baseline = updated[0].value if updated else None
        source = (
            imported_statistics_source
            if imported_statistics_source is not None
            else self._statistics_import_source
        )
        await self._async_store_state(
            updated,
            stored_baseline,
            excluded_hours,
            source,
            self._secondary_statistics,
        )
        self._readings = updated
        self._statistics_baseline = stored_baseline
        self._statistics_excluded_hours = excluded_hours
        self._statistics_import_source = source

        self._async_delete_statistics_rows(self.statistic_id, delete_starts)
        self._async_publish_batches(batches)
        self._async_update_entity_statistics(self.unit, batches, delete_starts)
        self._notify_listeners()

        if self.cumulative_entity_id is not None:
            try:
                rebuild = self._cumulative_needs_rebuild
                cumulative = await self.hass.async_add_executor_job(
                    self._cumulative_hours,
                    updated,
                    excluded_hours,
                    None if rebuild else previous,
                )
                if self.cumulative_entity_id is not None:
                    if rebuild:
                        self._async_clear_cumulative_history()
                    else:
                        if (entity_id := self.recorded_cumulative_entity_id) is not None:
                            self._async_delete_statistics_rows(entity_id, delete_starts)
                        self._async_delete_statistics_rows(
                            self.cumulative_statistic_id, delete_starts
                        )
                    self._async_publish_cumulative_statistics(cumulative)
                    self._cumulative_needs_rebuild = False
            except Exception:
                self._cumulative_needs_rebuild = True
                _LOGGER.exception("Could not update cumulative statistics for %s", self.name)

        units = self.secondary_units
        if units and (batches or delete_starts):
            try:
                converted = await self.hass.async_add_executor_job(
                    partial(self._statistics_batches, allow_unavailable=True),
                    tuple(batch.hours for batch in batches),
                    units,
                )
                for unit in units:
                    self._async_delete_statistics_rows(
                        self.secondary_statistic_id(unit), delete_starts
                    )
                self._async_publish_batches(converted)
                for unit in units:
                    self._async_update_entity_statistics(
                        unit,
                        [
                            batch
                            for batch in converted
                            if batch.metadata["unit_of_measurement"] == unit
                        ],
                        delete_starts,
                    )
            except Exception:
                _LOGGER.exception("Could not update secondary statistics for %s", self.name)

    def _prepare_reading_statistics(
        self,
        updated: list[Reading],
        baseline: float | None,
        imported_excluded_hours: set[datetime] | None,
    ) -> tuple[set[datetime], tuple[datetime, ...], list[_StatisticsBatch]]:
        """Prepare the primary hours and imported gaps without consulting secondary units."""
        reference_unit = UNIT_CUBIC_METERS if self.unit_class == "volume" else UNIT_KWH
        update = changed_hourly_statistics(
            self._readings,
            updated,
            baseline,
            absolute_tolerance=convert_meter_value(
                DEFAULT_STATISTICS_ABS_TOLERANCE,
                self.meter_type,
                reference_unit,
                self.unit,
            ),
        )
        if imported_excluded_hours is None:
            excluded_hours = self._statistics_excluded_hours.copy()
            excluded_hours.difference_update(item.start for item in update.upsert)
        else:
            excluded_hours = imported_excluded_hours
        upsert = update.upsert
        if excluded_hours:
            upsert = tuple(item for item in upsert if item.start not in excluded_hours)
        delete_starts = set(update.delete_starts)
        delete_starts.update(excluded_hours - self._statistics_excluded_hours)
        batches = self._statistics_batches(
            tuple(batched(upsert, _STATISTICS_BATCH_SIZE)), (self.unit,)
        )
        return excluded_hours, tuple(sorted(delete_starts)), batches

    async def _async_store_state(
        self,
        readings: list[Reading],
        baseline: float | None,
        excluded_hours: set[datetime],
        import_source: str | None,
        secondary_statistics: dict[str, bool],
    ) -> None:
        """Save readings, history metadata, and secondary selections together."""
        data = {
            "readings": [
                {"timestamp": item.timestamp.isoformat(), "value": item.value}
                for item in readings
            ],
            "statistics_baseline": baseline,
            "statistics_excluded_hours": [
                item.isoformat() for item in sorted(excluded_hours)
            ],
            "statistics_import_source": import_source,
            "secondary_statistics": secondary_statistics,
            "dashboard_entity_ids": {
                unit: sorted(entity_ids)
                for unit, entity_ids in self._dashboard_entity_ids.items()
            },
        }
        if self.gas_conversion is not None:
            data["gas_conversion"] = self.gas_conversion.as_input()
        await self._store.async_save(data)

    def _statistics_batches(
        self,
        chunks: tuple[tuple[HourlyConsumption, ...], ...],
        units: tuple[str, ...],
        *,
        allow_unavailable: bool = False,
    ) -> list[_StatisticsBatch]:
        """Share hours across units and optionally reject gaps before publishing."""
        if not chunks:
            return []
        maximum = None
        if not allow_unavailable:
            maximum = max(
                (
                    max(abs(hour.consumption), abs(hour.cumulative))
                    for hours in chunks
                    for hour in hours
                ),
                default=0.0,
            )
        scales = []
        for unit in units:
            convert = partial(
                convert_meter_value,
                meter_type=self.meter_type,
                source_unit=self.unit,
                target_unit=unit,
                gas_conversion=self.gas_conversion,
            )
            try:
                factor = convert(1.0)
                if maximum is not None:
                    # The largest magnitude bounds every row for a positive scale.
                    convert(maximum)
            except CsvTransferError as err:
                if not allow_unavailable:
                    if unit == self.unit:
                        error = "invalid_value"
                    elif meter_unit_class(unit) != self.unit_class:
                        error = "gas_statistics_conversion_failed"
                    else:
                        error = "secondary_statistics_conversion_failed"
                    raise ReadingError(error, str(err)) from err
                _LOGGER.warning(
                    "Secondary unit %s is unavailable for %s: %s", unit, self.name, err
                )
                factor = None
            scales.append((self._statistics_metadata(unit), factor))
        return [
            _StatisticsBatch(metadata, batch, factor)
            for batch in chunks
            for metadata, factor in scales
        ]

    @callback
    def _async_delete_statistics_rows(
        self, statistic_id: str, starts: tuple[datetime, ...]
    ) -> None:
        """Queue hour deletions for exactly one statistic."""
        if starts:
            get_instance(self.hass).queue_task(
                _DeleteStatisticsRowsTask(statistic_id, starts)
            )

    @callback
    def _async_publish_batches(self, batches: list[_StatisticsBatch]) -> None:
        """Queue validated UTC-hour batches for iteration on the recorder thread."""
        if batches:
            recorder = get_instance(self.hass)
            # The external-statistics wrapper would iterate each batch on the event loop.
            # Our metadata and UTC hour starts are generated by the integration.
            for batch in batches:
                recorder.async_import_statistics(batch.metadata, batch, Statistics)

    @callback
    def _async_update_entity_statistics(
        self,
        unit: str,
        batches: list[_StatisticsBatch],
        delete_starts: tuple[datetime, ...],
    ) -> None:
        """Keep the entity and its legacy dashboard source aligned on reading edits."""
        if (entity_id := self._history_entities.get(unit)) is None:
            return
        self._async_delete_statistics_rows(entity_id, delete_starts)
        self._async_publish_batches(
            [self._entity_statistics_batch(batch, entity_id) for batch in batches]
        )

    def _entity_statistics_batch(
        self, batch: _StatisticsBatch, entity_id: str
    ) -> _StatisticsBatch:
        """Use the absolute register for History and the same sums as the dashboard."""
        return replace(
            batch,
            metadata=self._entity_statistics_metadata(
                batch.metadata["unit_of_measurement"], entity_id
            ),
            state_baseline=self.statistics_baseline,
        )

    def _entity_statistics_metadata(self, unit: str, entity_id: str) -> StatisticMetaData:
        """Describe a meter's dated statistics as recorder-owned sensor statistics."""
        metadata = self._statistics_metadata(unit)
        metadata.update(statistic_id=entity_id, source=RECORDER_DOMAIN)
        return metadata

    def _statistics_metadata(self, unit: str) -> StatisticMetaData:
        """Describe the primary or a secondary statistic for the Energy Dashboard."""
        statistic_id = (
            self.statistic_id if unit == self.unit else self.secondary_statistic_id(unit)
        )
        return StatisticMetaData(
            has_sum=True,
            mean_type=StatisticMeanType.NONE,
            name=self.name if unit == self.unit else f"{self.name} ({unit})",
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_class=meter_unit_class(unit),
            unit_of_measurement=unit,
        )
