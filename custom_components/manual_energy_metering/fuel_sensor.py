"""Expose individual vehicle measurements and shared fleet sensors."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial

from homeassistant.components.recorder.const import DOMAIN as RECORDER_DOMAIN
from homeassistant.components.recorder.models import (
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.tasks import PurgeEntitiesTask
from homeassistant.components.recorder.util import get_instance
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfLength, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_LAST_READING,
    ATTR_LAST_READING_TIMESTAMP,
    ATTR_METER_UNIT,
    ATTR_READING_COUNT,
    ATTR_RECENT_READINGS,
    CONF_FINALIZED,
    CONF_METER_TYPE,
    DOMAIN,
    FUEL_TYPES,
    MAX_RECENT_READINGS,
    UNIT_LITERS,
)
from .entity_statistics import ManageEntityStatistics
from .fuel import FLEET_FIELDS, FuelGap, FuelHistory, FuelMeter
from .fuel_fleet import DATA_FLEET, FuelFleet
from .fuel_history import FuelStatistics, FuelTypeHistory, first_known_value
from .interpolation import Reading

FUEL_SENSORS = (
    SensorEntityDescription(
        key="value",
        translation_key="odometer",
        icon="mdi:counter",
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    SensorEntityDescription(
        key="distance",
        translation_key="distance",
        icon="mdi:map-marker-distance",
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="days_since_last_refueling",
        translation_key="days_since_last_refueling",
        icon="mdi:calendar-clock",
        native_unit_of_measurement=UnitOfTime.DAYS,
        suggested_unit_of_measurement=UnitOfTime.DAYS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="liters",
        translation_key="liters",
        icon="mdi:gas-station",
        native_unit_of_measurement=UNIT_LITERS,
        suggested_unit_of_measurement=UNIT_LITERS,
        device_class=SensorDeviceClass.VOLUME_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="amount",
        translation_key="amount",
        icon="mdi:cash",
        native_unit_of_measurement="€",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="fuel_type",
        translation_key="fuel_type",
        icon="mdi:fuel",
    ),
    SensorEntityDescription(
        key="consumption",
        translation_key="consumption",
        icon="mdi:speedometer",
        native_unit_of_measurement="L/100 km",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="price_per_liter",
        translation_key="price_per_liter",
        icon="mdi:currency-eur",
        native_unit_of_measurement="€/L",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
    ),
    SensorEntityDescription(
        key="cost_per_100km",
        translation_key="cost_per_100km",
        icon="mdi:cash",
        native_unit_of_measurement="€/100 km",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="total_liters",
        translation_key="total_liters",
        icon="mdi:gas-station",
        native_unit_of_measurement=UNIT_LITERS,
        suggested_unit_of_measurement=UNIT_LITERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="total_amount",
        translation_key="total_amount",
        icon="mdi:cash-multiple",
        native_unit_of_measurement="€",
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="total_distance",
        translation_key="total_distance",
        icon="mdi:map-marker-distance",
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        suggested_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="average_days_since_last_refueling",
        translation_key="average_days_since_last_refueling",
        icon="mdi:calendar-clock",
        native_unit_of_measurement=UnitOfTime.DAYS,
        suggested_unit_of_measurement=UnitOfTime.DAYS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="average_consumption",
        translation_key="average_consumption",
        icon="mdi:speedometer",
        native_unit_of_measurement="L/100 km",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="average_price_per_liter",
        translation_key="average_price_per_liter",
        icon="mdi:currency-eur",
        native_unit_of_measurement="€/L",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
    ),
    SensorEntityDescription(
        key="average_cost_per_100km",
        translation_key="average_cost_per_100km",
        icon="mdi:cash",
        native_unit_of_measurement="€/100 km",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
)


FLEET_SENSORS = tuple(
    replace(description, translation_key=f"fleet_{description.key}")
    for description in FUEL_SENSORS
    if description.key in FLEET_FIELDS
)


class FuelSensor(SensorEntity):
    """Track one vehicle or fleet measurement and keep its dated history in sync."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = frozenset({ATTR_RECENT_READINGS})

    def __init__(
        self, meter: FuelHistory, description: SensorEntityDescription
    ) -> None:
        """Assign vehicle-specific or stable shared sensor identities."""
        self._meter = meter
        self.entity_description = description
        self._field = description.key
        if isinstance(meter, FuelMeter):
            self._attr_unique_id = (
                meter.meter_id
                if self._field == "value"
                else f"{meter.meter_id}_{self._field}"
            )
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, meter.meter_id)},
                name=meter.name,
                manufacturer="Manual Energy Metering",
                model=meter.meter_type,
            )
        else:
            self._attr_unique_id = f"{DOMAIN}_fleet_{self._field}"
        self._recorded = False
        self._previous: tuple[Reading | FuelGap, ...] | None = None

    @property
    def native_value(self) -> float | str | None:
        """Return the value at the current time, including interpolation of future entries."""
        return self._meter.value_at(self._field, dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict | None:
        """Expose vehicle status, recent receipts and fuel suggestions on the odometer."""
        if self._field != "value" or not isinstance(self._meter, FuelMeter):
            return None
        latest = self._meter.latest_reading
        readings = self._meter.readings
        return {
            CONF_METER_TYPE: self._meter.meter_type,
            CONF_FINALIZED: self._meter.finalized,
            ATTR_METER_UNIT: self._meter.unit,
            ATTR_READING_COUNT: len(readings),
            ATTR_LAST_READING: latest.value if latest else None,
            ATTR_LAST_READING_TIMESTAMP: latest.timestamp.isoformat()
            if latest
            else None,
            ATTR_RECENT_READINGS: [
                item.as_dict() for item in readings[-MAX_RECENT_READINGS:]
            ],
            "fuel_types": FUEL_TYPES,
        }

    async def async_added_to_hass(self) -> None:
        """Take ownership of recorded numeric statistics before the first state write."""
        await super().async_added_to_hass()
        self._meter.entity_ids[self._field] = self.entity_id
        self.async_on_remove(partial(self._meter.entity_ids.pop, self._field, None))
        recorder = get_instance(self.hass)
        self._recorded = recorder.entity_filter is None or recorder.entity_filter(
            self.entity_id
        )
        if self._recorded and self._field != "fuel_type":
            recorder.queue_task(ManageEntityStatistics(self.entity_id, True))
            self.async_on_remove(
                partial(
                    recorder.queue_task, ManageEntityStatistics(self.entity_id, False)
                )
            )
        self.async_on_remove(self._meter.async_add_listener(self._handle_update))
        self.async_on_remove(
            async_track_time_interval(
                self.hass, self._handle_interval, timedelta(minutes=1)
            )
        )
        self._previous = None
        self._publish_statistics()

    @callback
    def _publish_statistics(self) -> None:
        """Queue changed numeric series, including a full backfill after reload."""
        if not self._recorded or self._field == "fuel_type":
            return
        if isinstance(self._meter, FuelFleet) and not self._meter.has_snapshot:
            return
        points = self._meter.series(self._field)
        if self._previous == points:
            return
        has_sum = self.state_class == SensorStateClass.TOTAL_INCREASING
        # The odometer starts at the first recorded mileage. Vehicle totals
        # already include the first receipt and therefore start from zero.
        baseline = None
        if has_sum:
            baseline = 0.0
            if self._field == "value":
                baseline = first_known_value(points)
        metadata = StatisticMetaData(
            statistic_id=self.entity_id,
            source=RECORDER_DOMAIN,
            name=None,
            has_sum=has_sum,
            mean_type=StatisticMeanType.NONE
            if has_sum
            else StatisticMeanType.ARITHMETIC,
            unit_of_measurement=self.native_unit_of_measurement,
            unit_class={
                SensorDeviceClass.DISTANCE: "distance",
                SensorDeviceClass.DURATION: "duration",
                SensorDeviceClass.VOLUME: "volume",
                SensorDeviceClass.VOLUME_STORAGE: "volume",
            }.get(self.device_class),
        )
        task = FuelStatistics(metadata, points, self._previous, baseline)
        fleet = self.hass.data.get(DOMAIN, {}).get(DATA_FLEET)
        if isinstance(self._meter, FuelMeter) and fleet is not None:
            fleet.async_queue_vehicle_history(task)
        else:
            get_instance(self.hass).queue_task(task)
        self._previous = points

    @callback
    def _async_write_ha_state(self) -> None:
        """Keep live state changes from masking the dated History graph."""
        previous = self.hass.states.get(self.entity_id)
        super()._async_write_ha_state()
        current = self.hass.states.get(self.entity_id)
        if not self._recorded or current is None or current is previous:
            return
        if self._field == "fuel_type":
            self._publish_fuel_type()
        else:
            get_instance(self.hass).queue_task(
                PurgeEntitiesTask(
                    (self.entity_id,).__contains__,
                    current.last_updated + timedelta(microseconds=1),
                )
            )

    @callback
    def _publish_fuel_type(self) -> None:
        """Backfill the fuel type even when a historical correction leaves the latest state unchanged."""
        get_instance(self.hass).queue_task(
            FuelTypeHistory(self.entity_id, self._meter.readings)
        )

    @callback
    def _handle_update(self) -> None:
        """Refresh one sensor after a receipt has been committed."""
        self._publish_statistics()
        previous = self.hass.states.get(self.entity_id)
        self.async_write_ha_state()
        if (
            self._recorded
            and self._field == "fuel_type"
            and previous is self.hass.states.get(self.entity_id)
        ):
            self._publish_fuel_type()

    @callback
    def _handle_interval(self, now: datetime) -> None:
        """Advance live values up to and including the last scheduled refueling."""
        latest = self._meter.latest_reading
        if latest and now <= latest.timestamp + timedelta(minutes=1):
            self.async_write_ha_state()
