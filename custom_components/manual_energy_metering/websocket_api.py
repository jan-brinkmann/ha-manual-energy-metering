"""WebSocket API for the meter-reading frontend."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import voluptuous as vol
from awesomeversion import AwesomeVersion
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import (
    ATTR_STATISTIC_ID,
    ATTR_TIMESTAMP,
    ATTR_VALUE,
    CONF_CONFIG_ENTRY_ID,
    CONF_FINALIZED,
    CONF_METER_TYPE,
    CONF_UNIT,
    DOMAIN,
    FUEL_TYPES,
    METER_TYPE_GAS,
    UTILITY_METER_TYPES,
)
from .csv_transfer import (
    CONF_GAS_CALORIFIC_VALUE,
    CONF_GAS_CORRECTION_FACTOR,
    CsvStatisticsHour,
    CsvTransferError,
    GasConversion,
    convert_meter_value,
    convert_readings_unit,
    export_filename,
    export_meter_csv,
    export_statistics_csv,
)
from .fuel import FLEET_FIELDS, FUEL_FIELDS, FuelMeter, FuelReading
from .fuel_csv import export_fuel_csv
from .fuel_fleet import DATA_FLEET, active_vehicles
from .fuel_history import has_isolated_endpoint
from .fuel_sensor import FUEL_SENSORS
from .interpolation import ONE_HOUR, hourly_consumption, paginate_readings
from .meter import ManualEnergyMetering, ReadingError
from .statistics_export import (
    async_export_statistic,
    async_list_exportable_statistics,
)

WS_LIST_READINGS = f"{DOMAIN}/readings/list"
WS_FLEET_HISTORY = f"{DOMAIN}/fuel/history"
WS_ADD_READING = f"{DOMAIN}/readings/add"
WS_UPDATE_READING = f"{DOMAIN}/readings/update"
WS_DELETE_READING = f"{DOMAIN}/readings/delete"
WS_CARD_ADD_READING = f"{DOMAIN}/card/add"
WS_EXPORT_READINGS = f"{DOMAIN}/readings/export"
WS_SET_CONVERTED_STATISTICS = f"{DOMAIN}/statistics/set_converted"
WS_SET_SECONDARY_UNIT = f"{DOMAIN}/statistics/set_secondary_unit"
WS_LIST_EXPORT_STATISTICS = f"{DOMAIN}/statistics/list"
WS_EXPORT_STATISTIC = f"{DOMAIN}/statistics/export"
PAGE_SCHEMA = vol.All(vol.Coerce(int), vol.Range(min=1))
_REFUELING_FIELDS = {
    vol.Optional(key): bool if key == "full_tank" else vol.Any(None, int, float, str)
    for key in FUEL_FIELDS
}
_HISTORY_SUPPORTS_EXTERNAL_STATISTICS = AwesomeVersion(__version__) >= "2026.11.1"


def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register commands used by the management panel and dashboard card."""
    websocket_api.async_register_command(hass, websocket_list_readings)
    websocket_api.async_register_command(hass, websocket_fleet_history)
    websocket_api.async_register_command(hass, websocket_add_reading)
    websocket_api.async_register_command(hass, websocket_update_reading)
    websocket_api.async_register_command(hass, websocket_delete_reading)
    websocket_api.async_register_command(hass, websocket_card_add_reading)
    websocket_api.async_register_command(hass, websocket_export_readings)
    websocket_api.async_register_command(hass, websocket_set_converted_statistics)
    websocket_api.async_register_command(hass, websocket_set_secondary_unit)
    websocket_api.async_register_command(
        hass, websocket_list_export_statistics
    )
    websocket_api.async_register_command(hass, websocket_export_statistic)


def _meter_for_message(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> ManualEnergyMetering | FuelMeter | None:
    """Resolve a loaded meter and report a WebSocket error if unavailable."""
    entry = hass.config_entries.async_get_entry(msg[CONF_CONFIG_ENTRY_ID])
    if entry is None or entry.domain != DOMAIN:
        connection.send_error(
            msg["id"], "entry_not_found", "The selected meter does not exist."
        )
        return None
    if entry.state is not ConfigEntryState.LOADED:
        connection.send_error(
            msg["id"], "entry_not_loaded", "The selected meter is not loaded."
        )
        return None
    return entry.runtime_data


def _statistics_history_url(
    statistic_id: str, start: datetime | None, last: datetime | None, *,
    include_last_hour: bool = False,
) -> str | None:
    """Include the last hourly point or the final change in a state history."""
    if (
        start is None
        or last is None
        or start > last
        or (start == last and not include_last_hour)
        or (":" in statistic_id and not _HISTORY_SUPPORTS_EXTERNAL_STATISTICS)
    ):
        return None

    end = last.replace(minute=0, second=0, microsecond=0)
    if end < last or include_last_hour:
        # State changes and isolated measurements can start exactly on the hour.
        end += ONE_HOUR
    params = urlencode(
        {
            "entity_id": statistic_id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "back": "1",
        }
    )
    return f"/history?{params}"


def _export_statistics_history_url(item: dict[str, Any]) -> str | None:
    """Link to the export source's readings or hourly statistics in History."""
    first_reading = item["first_reading"]
    last_reading = item["last_reading"]
    if first_reading is None or last_reading is None:
        return None

    start = datetime.fromisoformat(first_reading["timestamp"])
    last = datetime.fromisoformat(last_reading["timestamp"])
    if item["export_mode"] == "statistics" and start == last:
        # A single hourly value is plotted at the end of its interval.
        start -= ONE_HOUR
    return _statistics_history_url(
        item.get("energy_statistic_id", item[ATTR_STATISTIC_ID]), start, last
    )


def _fuel_history_url(
    sources: list[tuple[str, str, tuple[FuelReading, ...]]],
) -> str | None:
    """Cover the full time range of the selected sensors, including isolated endpoints."""
    if not sources:
        return None
    start = min(rows[0].timestamp for _, _, rows in sources)
    last, include_last_hour = max(
        (rows[-1].timestamp, field == "fuel_type" or has_isolated_endpoint(rows, field))
        for field, _, rows in sources
    )
    return _statistics_history_url(
        ",".join(entity_id for _, entity_id, _ in sources),
        start.replace(minute=0, second=0, microsecond=0),
        last,
        include_last_hour=include_last_hour,
    )


def _fuel_comparison_urls(
    hass: HomeAssistant, vehicles: list[FuelMeter]
) -> dict[str, str | None]:
    """Link comparable measurements individually and all available averages together."""
    histories = [(meter.entity_ids, meter.readings) for meter in vehicles]
    registry = er.async_get(hass)
    urls = {}
    averages = []
    average_vehicles = set()
    for description in FUEL_SENSORS:
        field = description.key
        sources = []
        for index, (entity_ids, rows) in enumerate(histories):
            if (entity_id := entity_ids.get(field)) is None:
                continue
            if (entry := registry.async_get(entity_id)) is not None and entry.disabled:
                continue
            # A starting odometer is a measurement, but its zero totals are baselines.
            if any(
                getattr(row, field) is not None
                and (field not in FLEET_FIELDS or row.liters is not None)
                for row in reversed(rows)
            ):
                sources.append((field, entity_id, rows))
                if field.startswith("average_"):
                    average_vehicles.add(index)
        if len(sources) >= 2:
            urls[field] = _fuel_history_url(sources)
        if field.startswith("average_"):
            averages.extend(sources)
    if len(average_vehicles) >= 2:
        urls["all_averages"] = _fuel_history_url(averages)
    return urls


def _fleet_history_urls(hass: HomeAssistant) -> dict[str, str | None]:
    """Link to the actual registered fleet sensors, including renamed entities."""
    fleet = hass.data.get(DOMAIN, {}).get(DATA_FLEET)
    if fleet is None or fleet.latest_reading is None:
        return {}
    rows = fleet.readings
    return {
        field: _fuel_history_url([(field, entity_id, rows)])
        for field, entity_id in fleet.entity_ids.items()
        if any(getattr(row, field) is not None for row in reversed(rows))
    }


def _meter_payload(
    meter: ManualEnergyMetering | FuelMeter,
    requested_page: int | None = None,
    *,
    hass: HomeAssistant | None = None,
) -> dict[str, Any]:
    """Serialize refuelings or meter readings with their status and history links."""
    all_readings = meter.readings
    first_timestamp = all_readings[0].timestamp if all_readings else None
    last_timestamp = all_readings[-1].timestamp if all_readings else None
    readings, page, page_count = paginate_readings(all_readings, requested_page)
    if isinstance(meter, FuelMeter):
        vehicles = active_vehicles(hass) if hass else []
        show_groups = hass is not None and len(vehicles) > 1
        fleet = hass.data.get(DOMAIN, {}).get(DATA_FLEET) if show_groups else None
        return {
            "name": meter.name,
            CONF_METER_TYPE: meter.meter_type,
            CONF_FINALIZED: meter.finalized,
            "unit": meter.unit,
            "available_units": (meter.unit,),
            "fuel_types": FUEL_TYPES,
            "reading_count": len(all_readings),
            "page": page,
            "page_count": page_count,
            "is_latest_page": page == 1,
            "readings": [item.as_dict() for item in readings],
            "history_urls": {
                field: _fuel_history_url(
                    [(field, entity_id, all_readings)] if all_readings else []
                )
                for field, entity_id in meter.entity_ids.items()
                if field not in (
                    "days_since_last_refueling",
                    "average_days_since_last_refueling",
                )
                or any(getattr(row, field) is not None for row in all_readings)
            },
            "comparison_history_urls": (
                _fuel_comparison_urls(hass, vehicles) if show_groups else {}
            ),
            "fleet_history_urls": _fleet_history_urls(hass) if show_groups else {},
            "fleet_history_pending": bool(fleet and fleet.history_pending),
        }
    converted_unit = meter.converted_statistics_unit
    secondary_units = meter.secondary_units
    energy_statistic_id = meter.energy_statistic_id(meter.unit)
    reading_items = []
    for reading in readings:
        converted_values = {
            unit: meter.convert_register(reading.value, unit) for unit in secondary_units
        }
        item = {
            ATTR_TIMESTAMP: reading.timestamp.isoformat(),
            ATTR_VALUE: reading.value,
            "converted_values": converted_values,
        }
        if converted_unit is not None and converted_unit in converted_values:
            item["converted_value"] = converted_values[converted_unit]
        reading_items.append(item)

    return {
        "name": meter.name,
        CONF_METER_TYPE: meter.meter_type,
        CONF_FINALIZED: meter.finalized,
        ATTR_STATISTIC_ID: meter.statistic_id,
        "energy_statistic_id": energy_statistic_id,
        "statistics_history_url": _statistics_history_url(
            energy_statistic_id, first_timestamp, last_timestamp
        ),
        "cumulative_history_url": (
            _statistics_history_url(
                meter.cumulative_statistic_id, first_timestamp, last_timestamp
            )
            if meter.cumulative_entity_id is not None
            else None
        ),
        "secondary_statistics": {
            unit: meter.secondary_statistic_id(unit) for unit in secondary_units
        },
        "secondary_energy_statistics": {
            unit: meter.energy_statistic_id(unit) for unit in secondary_units
        },
        "converted_statistics": (
            {
                "unit": converted_unit,
                ATTR_STATISTIC_ID: (
                    meter.converted_statistic_id
                    if meter.converted_statistics_enabled
                    else None
                ),
            }
            if converted_unit is not None
            else None
        ),
        "unit": meter.unit,
        "available_units": (meter.unit, *meter.available_secondary_units),
        "reading_count": len(all_readings),
        "page": page,
        "page_count": page_count,
        "is_latest_page": page == 1,
        "readings": reading_items,
    }


def _card_payload(meter: ManualEnergyMetering | FuelMeter) -> dict[str, Any]:
    """Serialize the latest reading for a dashboard card."""
    latest = meter.latest_reading
    return {
        "name": meter.name,
        "unit": meter.unit,
        "last_reading": latest.value if latest else None,
        "last_reading_timestamp": (
            latest.timestamp.isoformat() if latest else None
        ),
    }


def _meter_for_entity(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> ManualEnergyMetering | FuelMeter | None:
    """Resolve a card's primary sensor after checking entity-level permissions."""
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_CONTROL):
        raise Unauthorized(entity_id=entity_id)

    entity_entry = er.async_get(hass).async_get(entity_id)
    if (
        entity_entry is None
        or entity_entry.platform != DOMAIN
        or entity_entry.config_entry_id is None
    ):
        connection.send_error(
            msg["id"],
            "entity_not_found",
            "The selected meter entity does not exist.",
        )
        return None

    entry = hass.config_entries.async_get_entry(entity_entry.config_entry_id)
    if entry is None or entry.domain != DOMAIN:
        connection.send_error(
            msg["id"], "entry_not_found", "The selected meter does not exist."
        )
        return None
    if entry.state is not ConfigEntryState.LOADED:
        connection.send_error(
            msg["id"], "entry_not_loaded", "The selected meter is not loaded."
        )
        return None
    meter: ManualEnergyMetering | FuelMeter = entry.runtime_data
    if entity_entry.unique_id != meter.meter_id:
        connection.send_error(
            msg["id"], "entity_not_found", "Select the primary meter entity."
        )
        return None
    return meter


def _refueling_fields(msg: dict[str, Any]) -> dict[str, Any]:
    """Extract optional receipt inputs without passing command metadata to the model."""
    return {key: msg[key] for key in FUEL_FIELDS if key in msg}


async def _async_send_updated_readings(
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    meter: ManualEnergyMetering | FuelMeter,
) -> None:
    """Return updated history links after the fleet has processed the saved receipt."""
    hass = meter.hass
    if isinstance(meter, FuelMeter) and (
        fleet := hass.data.get(DOMAIN, {}).get(DATA_FLEET)
    ):
        await fleet.async_wait_for_update()
    connection.send_result(msg["id"], _meter_payload(meter, msg.get("page"), hass=hass))


def _send_reading_error(
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    err: ReadingError,
) -> None:
    """Send a stable error code that the panel can localize."""
    connection.send_error(msg["id"], err.translation_key, str(err))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): WS_FLEET_HISTORY})
@websocket_api.async_response
async def websocket_fleet_history(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the links once the fleet statistics can be read by Home Assistant History."""
    if fleet := hass.data.get(DOMAIN, {}).get(DATA_FLEET):
        await fleet.async_wait_for_history()
    # A vehicle may have been disabled while the recorder was committing.
    links = _fleet_history_urls(hass) if len(active_vehicles(hass)) > 1 else {}
    connection.send_result(msg["id"], links)


@callback
@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_LIST_READINGS,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Optional("page"): PAGE_SCHEMA,
    }
)
def websocket_list_readings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return one reading page, newest timestamp first."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    connection.send_result(
        msg["id"], _meter_payload(meter, msg.get("page"), hass=hass)
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SET_CONVERTED_STATISTICS,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Required("enabled"): bool,
        vol.Optional("page"): PAGE_SCHEMA,
    }
)
@websocket_api.async_response
async def websocket_set_converted_statistics(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Enable or remove a gas meter's converted Energy Dashboard statistic."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    if isinstance(meter, FuelMeter):
        connection.send_error(msg["id"], "not_gas_meter", "Select a gas meter.")
        return
    try:
        await meter.async_set_converted_statistics(msg["enabled"])
    except ReadingError as err:
        _send_reading_error(connection, msg, err)
        return
    connection.send_result(msg["id"], _meter_payload(meter, msg.get("page")))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_SET_SECONDARY_UNIT,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Required(CONF_UNIT): str,
        vol.Required("enabled"): bool,
        vol.Optional("page"): PAGE_SCHEMA,
    }
)
@websocket_api.async_response
async def websocket_set_secondary_unit(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Select or deselect a secondary unit and return the current reading page."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    if isinstance(meter, FuelMeter):
        connection.send_error(msg["id"], "invalid_secondary_unit", "Select a utility meter.")
        return
    try:
        await meter.async_set_secondary_unit(msg[CONF_UNIT], msg["enabled"])
    except ReadingError as err:
        _send_reading_error(connection, msg, err)
        return
    connection.send_result(msg["id"], _meter_payload(meter, msg.get("page")))


def _export_utility_csv(meter: ManualEnergyMetering, target_unit: str) -> str:
    """Convert utility readings or rebuild imported hourly statistics for export."""
    converted_baseline = convert_meter_value(
        meter.statistics_baseline,
        meter.meter_type,
        meter.unit,
        target_unit,
        gas_conversion=meter.gas_conversion,
    )
    converted_readings = convert_readings_unit(
        meter.readings,
        meter.meter_type,
        meter.unit,
        target_unit,
        gas_conversion=meter.gas_conversion,
    )
    if meter.statistics_import_source:
        excluded = meter.excluded_statistics_hours
        statistics = tuple(
            CsvStatisticsHour(
                start=bucket.start,
                end=bucket.start + timedelta(hours=1),
                state=bucket.cumulative + converted_baseline,
                change=bucket.consumption,
                sum=bucket.cumulative,
            )
            for bucket in hourly_consumption(converted_readings, converted_baseline)
            if bucket.start not in excluded
        )
        if statistics:
            return export_statistics_csv(
                meter.name,
                meter.meter_type,
                target_unit,
                meter.statistics_import_source,
                statistics,
            )
    return export_meter_csv(
        meter.name, meter.meter_type, target_unit, converted_readings
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_EXPORT_READINGS,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Optional(CONF_UNIT): str,
    }
)
@websocket_api.async_response
async def websocket_export_readings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Export all vehicle receipts or utility readings in the requested unit."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    try:
        target_unit = str(msg.get(CONF_UNIT, meter.unit)).strip()
        if isinstance(meter, FuelMeter):
            if target_unit != meter.unit:
                raise CsvTransferError("csv_invalid_meter", "Vehicle exports use km.")
            content = await hass.async_add_executor_job(export_fuel_csv, meter.readings)
        else:
            content = _export_utility_csv(meter, target_unit)
    except CsvTransferError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "filename": export_filename(meter.name),
            "content": content,
            "unit": target_unit,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): WS_LIST_EXPORT_STATISTICS}
)
@websocket_api.async_response
async def websocket_list_export_statistics(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return exportable readings and statistics with their available History links."""
    items = await async_list_exportable_statistics(hass)
    for item in items:
        item["statistics_history_url"] = _export_statistics_history_url(item)
    connection.send_result(msg["id"], items)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_EXPORT_STATISTIC,
        vol.Required(ATTR_STATISTIC_ID): str,
        vol.Required(CONF_METER_TYPE): vol.In(UTILITY_METER_TYPES),
        vol.Optional(CONF_UNIT): str,
        vol.Optional(CONF_GAS_CALORIFIC_VALUE): vol.Any(str, int, float),
        vol.Optional(CONF_GAS_CORRECTION_FACTOR): vol.Any(str, int, float),
    }
)
@websocket_api.async_response
async def websocket_export_statistic(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Export readings or hourly history with optional factors for external gas."""
    try:
        gas_conversion = (
            GasConversion.from_input(msg)
            if msg[CONF_METER_TYPE] == METER_TYPE_GAS
            else None
        )
        exported = await async_export_statistic(
            hass,
            msg[ATTR_STATISTIC_ID],
            msg[CONF_METER_TYPE],
            msg.get(CONF_UNIT),
            gas_conversion=gas_conversion,
        )
    except CsvTransferError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], exported)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_ADD_READING,
        **_REFUELING_FIELDS,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Optional(ATTR_VALUE): vol.Any(None, int, float, str),
        vol.Required(ATTR_TIMESTAMP): str,
        vol.Optional("page"): PAGE_SCHEMA,
    }
)
@websocket_api.async_response
async def websocket_add_reading(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Add or correct a reading by timestamp on an active meter."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    try:
        await meter.async_add_reading(
            msg.get(ATTR_VALUE), msg[ATTR_TIMESTAMP], fields=_refueling_fields(msg)
        )
    except ReadingError as err:
        _send_reading_error(connection, msg, err)
        return
    await _async_send_updated_readings(connection, msg, meter)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_UPDATE_READING,
        **_REFUELING_FIELDS,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Required("original_timestamp"): str,
        vol.Optional(ATTR_VALUE): vol.Any(None, int, float, str),
        vol.Required(ATTR_TIMESTAMP): str,
        vol.Optional("page"): PAGE_SCHEMA,
    }
)
@websocket_api.async_response
async def websocket_update_reading(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Atomically update a reading or refueling on an active entry."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    try:
        await meter.async_update_reading(
            msg["original_timestamp"], msg.get(ATTR_VALUE), msg[ATTR_TIMESTAMP],
            fields=_refueling_fields(msg),
        )
    except ReadingError as err:
        _send_reading_error(connection, msg, err)
        return
    await _async_send_updated_readings(connection, msg, meter)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_DELETE_READING,
        vol.Required(CONF_CONFIG_ENTRY_ID): str,
        vol.Required(ATTR_TIMESTAMP): str,
        vol.Optional("page"): PAGE_SCHEMA,
    }
)
@websocket_api.async_response
async def websocket_delete_reading(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete one reading at its exact timestamp on an active meter."""
    if (meter := _meter_for_message(hass, connection, msg)) is None:
        return
    try:
        await meter.async_delete_reading(msg[ATTR_TIMESTAMP])
    except ReadingError as err:
        _send_reading_error(connection, msg, err)
        return
    await _async_send_updated_readings(connection, msg, meter)


@websocket_api.websocket_command(
    {
        vol.Required("type"): WS_CARD_ADD_READING,
        **_REFUELING_FIELDS,
        vol.Required("entity_id"): cv.entity_id,
        vol.Optional(ATTR_VALUE): vol.Any(None, int, float, str),
        vol.Required(ATTR_TIMESTAMP): str,
    }
)
@websocket_api.async_response
async def websocket_card_add_reading(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Add a reading to an active primary meter from an authorized dashboard card."""
    if (meter := _meter_for_entity(hass, connection, msg)) is None:
        return
    try:
        await meter.async_add_reading(
            msg.get(ATTR_VALUE), msg[ATTR_TIMESTAMP], fields=_refueling_fields(msg)
        )
    except ReadingError as err:
        _send_reading_error(connection, msg, err)
        return
    connection.send_result(msg["id"], _card_payload(meter))
