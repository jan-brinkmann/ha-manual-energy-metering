"""The Manual Energy Metering integration."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_TIMESTAMP,
    ATTR_VALUE,
    CONF_CONFIG_ENTRY_ID,
    CONF_IMPORTED_READINGS,
    CONF_IMPORTED_STATISTICS,
    CONF_METER_TYPE,
    CONF_VISION_COMPRESS_IMAGE,
    CONF_VISION_MODEL,
    CONF_VISION_PROMPT,
    DEFAULT_VISION_COMPRESS_IMAGE,
    DEFAULT_VISION_MODEL,
    DEFAULT_VISION_PROMPT,
    DOMAIN,
    METER_TYPE_FUEL,
    PLATFORMS,
    SERVICE_ADD_READING,
    SERVICE_ADD_REFUELING,
    SERVICE_DELETE_READING,
)
from .fuel import FUEL_FIELDS, FuelMeter
from .fuel_fleet import DATA_FLEET, FuelFleet
from .meter import ManualEnergyMetering, ReadingError
from .panel import async_register_readings_panel
from .vision_http import VisionRecognitionView
from .websocket_api import async_register_websocket_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LEGACY_METER_DISPLAY_UNIT = "meter_display_unit"
_LEGACY_DEFAULT_PROMPT_HASHES = frozenset(
    {
        "bb39dbcf5946bbb3aa9955026663c6c0dbd14293df8c4a3d88a6dc1b95739373",
        "d66ced6b8197c2ddcb6f8260ac39128ea78116b55b2fc998cc523aa69ea48253",
    }
)

ADD_READING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_VALUE): vol.Coerce(float),
        vol.Required(ATTR_TIMESTAMP): cv.datetime,
    }
)

DELETE_READING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_TIMESTAMP): cv.datetime,
    }
)

ADD_REFUELING_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_TIMESTAMP): cv.datetime,
        vol.Optional("odometer"): vol.Coerce(float),
        vol.Optional("trip_distance"): vol.Coerce(float),
        vol.Optional("days_since_last_refueling"): vol.Any(None, int, float, str),
        vol.Required("liters"): vol.Coerce(float),
        vol.Optional("amount"): vol.Coerce(float),
        vol.Optional("fuel_type"): cv.string,
        vol.Optional("full_tank", default=True): cv.boolean,
    }
)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up integration-level actions and the shared vehicle history."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault(DATA_FLEET, FuelFleet(hass, config))
    await async_register_readings_panel(hass)
    hass.http.register_view(VisionRecognitionView)
    async_register_websocket_commands(hass)

    def get_meter(call: ServiceCall) -> ManualEnergyMetering | FuelMeter:
        """Resolve a loaded meter from an action call."""
        entry_id: str = call.data[CONF_CONFIG_ENTRY_ID]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="entry_not_found",
            )
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="entry_not_loaded",
            )
        return entry.runtime_data

    async def async_add_reading(call: ServiceCall) -> None:
        """Handle the add reading action."""
        meter = get_meter(call)
        try:
            await meter.async_add_reading(
                call.data[ATTR_VALUE], call.data[ATTR_TIMESTAMP]
            )
        except ReadingError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=err.translation_key,
            ) from err

    async def async_add_refueling(call: ServiceCall) -> None:
        """Store a vehicle receipt using the same validation as the card and panel."""
        meter = get_meter(call)
        try:
            if not isinstance(meter, FuelMeter):
                raise ReadingError("invalid_refueling", "Select a vehicle")
            await meter.async_add_reading(
                call.data.get("odometer"),
                call.data[ATTR_TIMESTAMP],
                fields={key: call.data[key] for key in FUEL_FIELDS if key in call.data},
            )
        except ReadingError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=err.translation_key
            ) from err

    async def async_delete_reading(call: ServiceCall) -> None:
        """Handle the delete reading action."""
        meter = get_meter(call)
        try:
            await meter.async_delete_reading(call.data[ATTR_TIMESTAMP])
        except ReadingError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=err.translation_key,
            ) from err

    if not hass.services.has_service(DOMAIN, SERVICE_ADD_READING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_ADD_READING,
            async_add_reading,
            schema=ADD_READING_SCHEMA,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_ADD_REFUELING):
        hass.services.async_register(
            DOMAIN, SERVICE_ADD_REFUELING, async_add_refueling, schema=ADD_REFUELING_SCHEMA
        )
    if not hass.services.has_service(DOMAIN, SERVICE_DELETE_READING):
        hass.services.async_register(
            DOMAIN,
            SERVICE_DELETE_READING,
            async_delete_reading,
            schema=DELETE_READING_SCHEMA,
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one meter and subscribe to vehicle updates for the shared sensors."""
    name = entry.data.get(CONF_NAME, entry.title)
    meter = (
        FuelMeter(hass, entry, name)
        if entry.data[CONF_METER_TYPE] == METER_TYPE_FUEL
        else ManualEnergyMetering(hass, entry, name)
    )
    await meter.async_load()
    imported_readings = entry.data.get(CONF_IMPORTED_READINGS)
    if imported_readings is not None and not meter.readings:
        if isinstance(meter, FuelMeter):
            await meter.async_import_readings(imported_readings)
        else:
            await meter.async_import_readings(
                imported_readings, entry.data.get(CONF_IMPORTED_STATISTICS)
            )
    if (
        CONF_IMPORTED_READINGS in entry.data
        or CONF_IMPORTED_STATISTICS in entry.data
    ):
        data = dict(entry.data)
        data.pop(CONF_IMPORTED_READINGS, None)
        data.pop(CONF_IMPORTED_STATISTICS, None)
        hass.config_entries.async_update_entry(entry, data=data)
    entry.runtime_data = meter
    hass.data[DOMAIN][entry.entry_id] = meter

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if isinstance(meter, FuelMeter) and (fleet := hass.data[DOMAIN].get(DATA_FLEET)):
        await fleet.async_attach(entry)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Add vision defaults to utility entries and keep vehicle entries independent."""
    if entry.version > 6:
        return False
    if entry.data[CONF_METER_TYPE] == METER_TYPE_FUEL:
        return True

    data = dict(entry.data)
    if not isinstance(data.get(CONF_VISION_COMPRESS_IMAGE), bool):
        data[CONF_VISION_COMPRESS_IMAGE] = DEFAULT_VISION_COMPRESS_IMAGE
    model = data.get(CONF_VISION_MODEL)
    if not isinstance(model, str) or not model.strip():
        data[CONF_VISION_MODEL] = DEFAULT_VISION_MODEL
    prompt = data.get(CONF_VISION_PROMPT)
    if (
        not isinstance(prompt, str)
        or not prompt.strip()
        or sha256(prompt.encode()).hexdigest() in _LEGACY_DEFAULT_PROMPT_HASHES
    ):
        data[CONF_VISION_PROMPT] = DEFAULT_VISION_PROMPT
    data.pop(_LEGACY_METER_DISPLAY_UNIT, None)

    if entry.version < 6 or data != dict(entry.data):
        hass.config_entries.async_update_entry(entry, data=data, version=6)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Finish in-flight writes before unloading a configured meter."""
    await entry.runtime_data.async_wait_for_pending_writes()
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data[DOMAIN].pop(entry.entry_id, None)
    return True
