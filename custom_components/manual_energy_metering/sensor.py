"""Sensor platform for Manual Energy Metering."""

from __future__ import annotations

import logging
from datetime import timedelta
from functools import partial

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    ATTR_LAST_READING,
    ATTR_LAST_READING_TIMESTAMP,
    ATTR_METER_UNIT,
    ATTR_READING_COUNT,
    ATTR_RECENT_READINGS,
    ATTR_STATISTIC_ID,
    ATTR_TIMESTAMP,
    ATTR_VALUE,
    ATTR_VISION_CONFIGURED,
    CONF_FINALIZED,
    CONF_METER_TYPE,
    CONF_VISION_API_URL,
    CONF_VISION_COMPRESS_IMAGE,
    CONF_VISION_MODEL,
    DEFAULT_VISION_COMPRESS_IMAGE,
    DOMAIN,
    MAX_RECENT_READINGS,
    METER_TYPE_GAS,
    METER_TYPE_WATER,
    SECONDARY_UNIT_ID_SUFFIXES,
)
from .csv_transfer import meter_unit_class
from .fuel import FuelMeter
from .fuel_fleet import DATA_FLEET
from .fuel_sensor import FLEET_SENSORS, FUEL_SENSORS, FuelSensor
from .meter import ManualEnergyMetering

_LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Register the six shared sensors outside individual vehicle config entries."""
    if discovery_info and discovery_info.get(DATA_FLEET):
        fleet = hass.data[DOMAIN][DATA_FLEET]
        await async_get_current_platform().async_add_entities(
            [FuelSensor(fleet, item) for item in FLEET_SENSORS]
        )
        fleet.async_fleet_sensors_added()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up vehicle sensors or reconcile the utility meter's secondary units."""
    meter: ManualEnergyMetering | FuelMeter = entry.runtime_data
    if isinstance(meter, FuelMeter):
        async_add_entities([FuelSensor(meter, item) for item in FUEL_SENSORS])
        return
    platform = async_get_current_platform()
    registry = er.async_get(hass)

    async def update_secondary_sensor(unit: str, enabled: bool) -> None:
        """Add the selected sensor or remove its state and registry entry."""
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, meter.secondary_sensor_id(unit)
        )
        if enabled:
            registry_entry = registry.async_get(entity_id) if entity_id else None
            if registry_entry is not None and registry_entry.disabled:
                await meter.async_restore_dashboard_source(
                    unit, registry_entry.entity_id
                )
            elif entity_id not in platform.entities:
                await platform.async_add_entities(
                    [ManualEnergyMeteringSensor(meter, unit)]
                )
        elif entity_id is not None:
            if (entity := platform.entities.get(entity_id)) is not None:
                await entity.async_remove(force_remove=True)
            meter.async_clear_entity_history(entity_id)
            if registry.async_get(entity_id) is not None:
                registry.async_remove(entity_id)

    primary_id = registry.async_get_entity_id("sensor", DOMAIN, meter.meter_id)
    if primary_id and (primary := registry.async_get(primary_id)) and primary.disabled:
        await meter.async_restore_dashboard_source(meter.unit, primary_id)
    sensors = [ManualEnergyMeteringSensor(meter)]
    if registry.async_get_entity_id("sensor", DOMAIN, meter.cumulative_sensor_id):
        sensors.append(ManualEnergyMeteringSensor(meter, cumulative=True))
    async_add_entities(sensors)
    meter.async_update_secondary_sensor = update_secondary_sensor
    for units, enabled in (
        (meter.disabled_secondary_units, False),
        (meter.secondary_units, True),
    ):
        for unit in units:
            try:
                await update_secondary_sensor(unit, enabled)
            except Exception:
                _LOGGER.exception(
                    "Could not restore secondary sensor %s for %s", unit, meter.name
                )


class ManualEnergyMeteringSensor(SensorEntity):
    """Represent a register or the cumulative consumption on the meter device."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({ATTR_RECENT_READINGS})

    def __init__(
        self,
        meter: ManualEnergyMetering,
        secondary_unit: str | None = None,
        *,
        cumulative: bool = False,
    ) -> None:
        """Set up a register or an opt-in sensor with its own dated statistics."""
        self._meter = meter
        self._secondary_unit = secondary_unit
        self._cumulative = cumulative
        self._previous_entity_id: str | None = None
        unit = secondary_unit or meter.unit
        if cumulative:
            self._attr_entity_registry_enabled_default = False
            self._attr_translation_key = "cumulative_consumption"
            self._attr_unique_id = meter.cumulative_sensor_id
        else:
            self._attr_name = secondary_unit
            self._attr_unique_id = (
                meter.meter_id
                if secondary_unit is None
                else meter.secondary_sensor_id(unit)
            )
        suffix = SECONDARY_UNIT_ID_SUFFIXES.get(unit)
        if secondary_unit is not None and suffix is not None:
            object_id = slugify(f"{meter.name}_{suffix}")
            self.entity_id = f"sensor.{object_id}"
        self._attr_native_unit_of_measurement = unit
        self._attr_suggested_unit_of_measurement = unit
        unit_class = meter_unit_class(unit)
        self._attr_state_class = (
            SensorStateClass.TOTAL if cumulative else SensorStateClass.TOTAL_INCREASING
        )
        if meter.meter_type == METER_TYPE_WATER:
            self._attr_device_class = SensorDeviceClass.WATER
        elif meter.meter_type == METER_TYPE_GAS and unit_class == "volume":
            self._attr_device_class = SensorDeviceClass.GAS
        else:
            self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, meter.meter_id)},
            name=meter.name,
            manufacturer="Manual Energy Metering",
            model=meter.meter_type,
        )

    @property
    def native_value(self) -> float | None:
        """Return the current register or consumption in the sensor's native unit."""
        now = dt_util.utcnow()
        if self._cumulative:
            return self._meter.cumulative_consumption_at(now)
        value = self._meter.value_at(now)
        if value is None or self._secondary_unit is None:
            return value
        return self._meter.convert_register(value, self._secondary_unit)

    @property
    def extra_state_attributes(self) -> dict[str, object] | None:
        """Expose reading-entry metadata on the primary register sensor."""
        if self._cumulative or self._secondary_unit is not None:
            return None
        latest = self._meter.latest_reading
        return {
            CONF_METER_TYPE: self._meter.meter_type,
            CONF_FINALIZED: self._meter.finalized,
            ATTR_METER_UNIT: self._meter.unit,
            ATTR_READING_COUNT: len(self._meter.readings),
            ATTR_LAST_READING: latest.value if latest else None,
            ATTR_LAST_READING_TIMESTAMP: (
                latest.timestamp.isoformat() if latest else None
            ),
            ATTR_RECENT_READINGS: [
                {
                    ATTR_TIMESTAMP: reading.timestamp.isoformat(),
                    ATTR_VALUE: reading.value,
                }
                for reading in self._meter.readings[-MAX_RECENT_READINGS:]
            ],
            ATTR_STATISTIC_ID: self._meter.statistic_id,
            ATTR_VISION_CONFIGURED: bool(
                str(self._meter.entry.data.get(CONF_VISION_API_URL, "")).strip()
                and str(
                    self._meter.entry.data.get(CONF_VISION_MODEL, "")
                ).strip()
            ),
            CONF_VISION_COMPRESS_IMAGE: self._meter.entry.data.get(
                CONF_VISION_COMPRESS_IMAGE, DEFAULT_VISION_COMPRESS_IMAGE
            ),
        }

    async def async_added_to_hass(self) -> None:
        """Start the sensor's dated history and subscribe to meter updates."""
        await super().async_added_to_hass()
        if self._cumulative:
            self.async_on_remove(self._meter.async_stop_cumulative_history)
            await self._meter.async_start_cumulative_history(self.entity_id)
        else:
            unit = self._secondary_unit or self._meter.unit
            entity_id = self.entity_id
            previous_id = self._previous_entity_id
            self._previous_entity_id = entity_id
            if self._meter.async_attach_entity_history(unit, entity_id):
                self.async_on_remove(
                    partial(self._meter.async_detach_entity_history, unit, entity_id)
                )
                task = self.hass.async_create_background_task(
                    self._async_backfill_history(unit, entity_id, previous_id),
                    f"Backfill statistics for {entity_id}",
                )
                self.async_on_remove(task.cancel)
            else:
                await self._meter.async_restore_dashboard_source(
                    unit, entity_id, previous_id
                )
        self.async_on_remove(self._meter.async_add_listener(self._handle_update))
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._handle_interval, timedelta(minutes=1)
            )
        )

    async def async_will_remove_from_hass(self) -> None:
        """Restore the legacy source when the registry disables this register."""
        if not self._cumulative and self.registry_entry and self.registry_entry.disabled:
            unit = self._secondary_unit or self._meter.unit
            await self._meter.async_restore_dashboard_source(unit, self.entity_id)
        await super().async_will_remove_from_hass()

    async def _async_backfill_history(
        self, unit: str, entity_id: str, previous_id: str | None
    ) -> None:
        """Publish the dated rows before moving this meter's dashboard references."""
        try:
            if not await self._meter.async_backfill_entity_history(unit, entity_id):
                return
            await self._meter.async_migrate_dashboard_source(
                unit, entity_id, previous_id
            )
        except Exception:
            _LOGGER.exception("Could not reconcile history for %s", entity_id)

    @callback
    def _async_write_ha_state(self) -> None:
        """Publish the current value while showing the dated readings in History."""
        unit = self._secondary_unit or self._meter.unit
        use_dated_history = self.entity_id == (
            self._meter.recorded_cumulative_entity_id
            if self._cumulative
            else self._meter.energy_statistic_id(unit)
        )
        previous = self.hass.states.get(self.entity_id) if use_dated_history else None
        super()._async_write_ha_state()
        if use_dated_history:
            current = self.hass.states.get(self.entity_id)
            if current is not None and current is not previous:
                self._meter.async_discard_state_history(
                    self.entity_id, current.last_updated
                )

    @callback
    def _handle_update(self) -> None:
        """Write a newly stored reading."""
        self.async_write_ha_state()

    @callback
    def _handle_interval(self, now) -> None:
        """Refresh cumulative values and any ongoing register interpolation."""
        if self._cumulative or self._meter.is_interpolating_at(now):
            self.async_write_ha_state()
