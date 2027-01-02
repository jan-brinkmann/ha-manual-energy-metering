"""Maintain one read-only history for the enabled vehicles in Home Assistant."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime

from homeassistant.components.recorder.util import get_instance
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.typing import ConfigType

from .const import CONF_METER_TYPE, DOMAIN, METER_TYPE_FUEL
from .fuel import FuelHistory, FuelMeter, FuelReading
from .fuel_history import FuelStatistics
from .meter import ReadingError

_LOGGER = logging.getLogger(__name__)
DATA_FLEET = "fuel_fleet"


@callback
def active_vehicles(hass: HomeAssistant) -> list[FuelMeter]:
    """Select enabled vehicles, including those without receipts or individual sensors."""
    devices = hass.data.get(dr.DATA_REGISTRY)
    vehicles = []
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        meter = entry.runtime_data
        if entry.disabled_by or not isinstance(meter, FuelMeter):
            continue
        if devices is not None and any(
            device.disabled and (DOMAIN, meter.meter_id) in device.identifiers
            for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
        ):
            continue
        vehicles.append(meter)
    return vehicles


def _combined_history(histories: list[tuple[FuelReading, ...]]) -> list[FuelReading]:
    """Keep the final totals and last known interval for simultaneous purchases."""
    rows = FuelMeter.combined_readings(histories)
    combined: dict[datetime, FuelReading] = {}
    for row in rows:
        if row.days_since_last_refueling is None and row.timestamp in combined:
            row = replace(
                row,
                days_since_last_refueling=combined[row.timestamp].days_since_last_refueling,
            )
        combined[row.timestamp] = row
    return list(combined.values())


class FuelFleet(FuelHistory):
    """Refresh one shared timeline on receipt changes and vehicle lifecycle events."""

    def __init__(self, hass: HomeAssistant, config: ConfigType) -> None:
        """Defer registration of the fleet sensors until the first vehicle is set up."""
        super().__init__("All vehicles")
        self._hass = hass
        self._config = config
        self._registered = False
        self._initial_backfills: list[FuelStatistics] | None = []
        self._fleet_sensors_added = False
        self.has_snapshot = False
        self._commit: asyncio.Future[None] | None = None
        self._pending = False
        self._task: asyncio.Task[None] | None = None

    async def async_attach(self, entry: ConfigEntry) -> None:
        """Subscribe to a vehicle until unload and register the shared platform once."""
        entry.async_on_unload(
            entry.runtime_data.async_add_listener(self._schedule_update)
        )
        entry.async_on_unload(entry.async_on_state_change(self._schedule_update))
        if not self._registered:
            self._registered = True
            self._hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_updated
            )
            # The shared sensors must outlive the vehicle that first enabled them.
            await async_load_platform(
                self._hass, Platform.SENSOR, DOMAIN, {DATA_FLEET: True}, self._config
            )
        if entry.state is ConfigEntryState.LOADED:
            self._schedule_update()

    @callback
    def async_queue_vehicle_history(self, task: FuelStatistics) -> None:
        """Give the shared sensors priority over the per-vehicle startup backfills."""
        if self._initial_backfills is None:
            get_instance(self._hass).queue_task(task)
        else:
            self._initial_backfills.append(task)

    @callback
    def async_fleet_sensors_added(self) -> None:
        """Release individual backfills once the fleet sensors and their data are ready."""
        self._fleet_sensors_added = True
        self._history_queued()

    @callback
    def _history_queued(self) -> None:
        """Track the fleet commit before submitting deferred individual histories."""
        if not self.has_snapshot or not self._fleet_sensors_added:
            return
        recorder = get_instance(self._hass)
        self._commit = recorder.async_get_commit_future()
        if self._initial_backfills is not None:
            for task in self._initial_backfills:
                recorder.queue_task(task)
            self._initial_backfills = None

    @property
    def history_pending(self) -> bool:
        """Indicate that the recorder has not yet committed the latest fleet values."""
        return (self._task is not None and not self._task.done()) or (
            self._commit is not None and not self._commit.done()
        )

    async def async_wait_for_history(self) -> None:
        """Wait for the latest fleet commit, including changes made during the wait."""
        await self.async_wait_for_update()
        while self._commit is not None and not self._commit.done():
            await asyncio.shield(self._commit)
            await self.async_wait_for_update()

    async def async_wait_for_update(self) -> None:
        """Wait for the latest snapshot without cancelling a shared refresh on disconnect."""
        if self._task is not None and not self._task.done():
            await asyncio.shield(self._task)

    @callback
    def _device_updated(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        """Recalculate if a vehicle was disabled or enabled at device level."""
        data = event.data
        if data["action"] != "update" or "disabled_by" not in data["changes"]:
            return
        device = dr.async_get(self._hass).async_get(data["device_id"])
        if device and any(domain == DOMAIN for domain, _ in device.identifiers):
            self._schedule_update()

    @callback
    def _schedule_update(self) -> None:
        """Coalesce rapid changes into one background calculation."""
        self._pending = True
        if self._task is None or self._task.done():
            self._task = self._hass.async_create_task(
                self._async_update(), f"{DOMAIN} refresh vehicle totals"
            )

    async def _async_update(self) -> None:
        """Discard superseded snapshots before publishing a new history to the sensors."""
        while self._pending:
            self._pending = False
            # Reload holds the entry lock across unload and setup. Do not publish
            # an empty or partial fleet while an enabled vehicle is being reloaded.
            for entry in self._hass.config_entries.async_entries(
                DOMAIN, include_disabled=False
            ):
                if (
                    entry.data.get(CONF_METER_TYPE) == METER_TYPE_FUEL
                    and entry.setup_lock.locked()
                ):
                    async with entry.setup_lock:
                        pass
            if self._pending:
                continue
            vehicles = sorted(
                active_vehicles(self._hass), key=lambda meter: meter.meter_id
            )
            try:
                rows = await self._hass.async_add_executor_job(
                    _combined_history, [meter.readings for meter in vehicles]
                )
            except ReadingError:
                _LOGGER.exception("Could not calculate the combined vehicle history")
                rows = []
            if self._pending:
                continue
            if not self.has_snapshot or rows != self._readings:
                self._readings = rows
                self.has_snapshot = True
                self._notify_listeners()
                self._history_queued()
