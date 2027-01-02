"""Config flow for Manual Energy Metering."""

from __future__ import annotations

from functools import partial
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow
from homeassistant.const import CONF_NAME, UnitOfLength
from homeassistant.helpers import http
from homeassistant.helpers.selector import (
    FileSelector,
    FileSelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_CLEAR_VISION_API_TOKEN,
    CONF_CSV_CONTENT,
    CONF_FINALIZED,
    CONF_IMPORTED_READINGS,
    CONF_IMPORTED_STATISTICS,
    CONF_METER_ID,
    CONF_METER_TYPE,
    CONF_UNIT,
    CONF_VISION_API_TOKEN,
    CONF_VISION_API_URL,
    CONF_VISION_COMPRESS_IMAGE,
    CONF_VISION_MODEL,
    CONF_VISION_PROMPT,
    DEFAULT_VISION_COMPRESS_IMAGE,
    DEFAULT_VISION_MODEL,
    DEFAULT_VISION_PROMPT,
    DOMAIN,
    METER_TYPE_FUEL,
    METER_TYPE_GAS,
    METER_TYPE_WATER,
    METER_TYPES,
    UNIT_KWH,
    UNIT_LITERS,
)
from .csv_transfer import (
    CONF_GAS_CALORIFIC_VALUE,
    CONF_GAS_CORRECTION_FACTOR,
    DEFAULT_GAS_CONVERSION,
    METER_UNITS,
    STATISTICS_CSV_FORMAT_VERSION,
    CsvTransferError,
    GasConversion,
    convert_meter_csv_unit,
    parse_meter_csv,
    validate_meter_name,
)
from .fuel import FuelMeter
from .fuel_csv import read_uploaded_fuel_csv
from .meter import ReadingError
from .panel import async_register_import_ui
from .vision import VisionError, chat_completions_url, normalize_vision_url

_HEADER_FRONTEND_BASE = "HA-Frontend-Base"
_FUEL_CSV_SELECTOR = FileSelector(FileSelectorConfig(accept=".csv,text/csv"))


def _gas_conversion_fields(defaults: dict[str, Any]) -> dict[vol.Marker, Any]:
    """Build the editable per-meter gas conversion fields."""
    return {
        vol.Required(
            CONF_GAS_CALORIFIC_VALUE,
            default=defaults.get(
                CONF_GAS_CALORIFIC_VALUE, DEFAULT_GAS_CONVERSION.calorific_value
            ),
        ): NumberSelector(
            NumberSelectorConfig(min=0, step="any", unit_of_measurement="kWh/m³")
        ),
        vol.Required(
            CONF_GAS_CORRECTION_FACTOR,
            default=defaults.get(
                CONF_GAS_CORRECTION_FACTOR, DEFAULT_GAS_CONVERSION.correction_factor
            ),
        ): NumberSelector(NumberSelectorConfig(min=0, step="any")),
    }


def _vision_schema(
    defaults: dict[str, Any],
    *,
    reconfigure: bool = False,
) -> vol.Schema:
    """Build the per-meter vision form with a clearable address suggestion."""
    fields: dict[vol.Marker, Any] = {
        vol.Optional(
            CONF_VISION_API_URL,
            description={"suggested_value": defaults.get(CONF_VISION_API_URL, "")},
        ): TextSelector(),
        vol.Optional(
            CONF_VISION_API_TOKEN,
            default=(
                "" if reconfigure else defaults.get(CONF_VISION_API_TOKEN, "")
            ),
        ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        vol.Required(
            CONF_VISION_MODEL,
            default=defaults.get(CONF_VISION_MODEL, DEFAULT_VISION_MODEL),
        ): TextSelector(),
        vol.Required(
            CONF_VISION_PROMPT,
            default=defaults.get(CONF_VISION_PROMPT, DEFAULT_VISION_PROMPT),
        ): TextSelector(TextSelectorConfig(multiline=True)),
        vol.Optional(
            CONF_VISION_COMPRESS_IMAGE,
            default=defaults.get(
                CONF_VISION_COMPRESS_IMAGE, DEFAULT_VISION_COMPRESS_IMAGE
            ),
        ): bool,
    }
    if reconfigure:
        fields[
            vol.Optional(
                CONF_CLEAR_VISION_API_TOKEN,
                default=defaults.get(CONF_CLEAR_VISION_API_TOKEN, False),
            )
        ] = bool
    return vol.Schema(fields)


def _normalize_vision_input(user_input: dict[str, Any]) -> dict[str, Any]:
    """Normalize the optional provider settings."""
    return {
        CONF_VISION_API_URL: normalize_vision_url(
            user_input.get(CONF_VISION_API_URL, "")
        ),
        CONF_VISION_API_TOKEN: user_input.get(
            CONF_VISION_API_TOKEN, ""
        ).strip(),
        CONF_VISION_MODEL: user_input.get(
            CONF_VISION_MODEL, DEFAULT_VISION_MODEL
        ).strip(),
        CONF_VISION_PROMPT: user_input.get(
            CONF_VISION_PROMPT, DEFAULT_VISION_PROMPT
        ).strip(),
        CONF_VISION_COMPRESS_IMAGE: bool(
            user_input.get(
                CONF_VISION_COMPRESS_IMAGE, DEFAULT_VISION_COMPRESS_IMAGE
            )
        ),
    }


def _vision_input_errors(data: dict[str, Any]) -> dict[str, str]:
    """Validate a disabled or complete per-meter provider configuration."""
    errors: dict[str, str] = {}
    api_url = data[CONF_VISION_API_URL]
    model = data[CONF_VISION_MODEL]
    if api_url:
        try:
            chat_completions_url(api_url)
        except VisionError:
            errors[CONF_VISION_API_URL] = "invalid_url"
    if not model:
        errors[CONF_VISION_MODEL] = "required"
    if not data[CONF_VISION_PROMPT]:
        errors[CONF_VISION_PROMPT] = "required"
    return errors


class ManualEnergyMeteringConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a Manual Energy Metering config flow."""

    VERSION = 6

    def __init__(self) -> None:
        """Initialize the flow."""
        self._meter_data: dict[str, Any] = {}
        self._import_readings: list[dict[str, Any]] | None = None
        self._import_statistics: dict[str, Any] | None = None
        self._frontend_base: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Choose meter creation, CSV import, or statistics export."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["manual", "import_csv", "export_statistics"],
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Choose the vehicle import or the unit and settings for a utility meter."""
        if user_input is not None:
            self._import_readings = None
            self._import_statistics = None
            self._meter_data = user_input
            if user_input[CONF_METER_TYPE] == METER_TYPE_FUEL:
                self._meter_data[CONF_UNIT] = UnitOfLength.KILOMETERS
                return await self.async_step_fuel_import()
            return await self.async_step_unit()

        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME): str,
                    vol.Required(CONF_METER_TYPE): SelectSelector(
                        SelectSelectorConfig(
                            options=list(METER_TYPES),
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key=CONF_METER_TYPE,
                        )
                    ),
                }
            ),
        )

    async def async_step_fuel_import(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Optionally import a vehicle's receipts before creating its config entry."""
        errors: dict[str, str] = {}
        line = ""
        if user_input is not None:
            file_id = user_input.get("fuel_csv")
            if not file_id:
                return await self._async_create_meter()
            try:
                self._import_readings = await self.hass.async_add_executor_job(
                    read_uploaded_fuel_csv, self.hass, file_id
                )
            except CsvTransferError as err:
                errors["fuel_csv"] = err.code
                line = str(err)
            else:
                return await self._async_create_meter()

        return self.async_show_form(
            step_id="fuel_import",
            data_schema=vol.Schema({vol.Optional("fuel_csv"): _FUEL_CSV_SELECTOR}),
            errors=errors,
            description_placeholders={"line": line},
            last_step=True,
        )

    async def async_step_import_csv(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Import a CSV using its chosen unit and any supplied gas factors."""
        if user_input is not None:
            try:
                imported = parse_meter_csv(user_input[CONF_CSV_CONTENT])
                gas_conversion = (
                    GasConversion.from_input(user_input)
                    if imported.meter_type == METER_TYPE_GAS
                    else None
                )
                imported = convert_meter_csv_unit(
                    imported,
                    user_input.get(CONF_UNIT, imported.unit),
                    gas_conversion=gas_conversion,
                )
            except (CsvTransferError, KeyError, TypeError):
                return await self._async_show_csv_import()
            try:
                name = validate_meter_name(user_input.get(CONF_NAME, ""))
            except CsvTransferError:
                return await self._async_show_csv_import()
            self._meter_data = {
                CONF_NAME: name,
                CONF_METER_TYPE: imported.meter_type,
                CONF_UNIT: imported.unit,
            }
            if gas_conversion is not None:
                self._meter_data.update(gas_conversion.as_input())
            self._import_readings = [
                {
                    "timestamp": reading.timestamp.isoformat(),
                    "value": reading.value,
                }
                for reading in imported.readings
            ]
            self._import_statistics = (
                {
                    "source_statistic_id": imported.source_statistic_id,
                    "excluded_hour_starts": [
                        item.isoformat()
                        for item in imported.excluded_hour_starts
                    ],
                }
                if imported.format_version == STATISTICS_CSV_FORMAT_VERSION
                else None
            )
            return self.async_external_step_done(next_step_id="vision")
        return await self._async_show_csv_import()

    async def _async_show_csv_import(self) -> dict[str, Any]:
        """Expose the file picker used by the external import step."""
        url = await self._async_external_panel_url(
            f"import_flow={self.flow_id}"
        )
        return self.async_external_step(step_id="import_csv", url=url)

    async def async_step_export_statistics(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Export a physical meter's long-term statistics through the panel."""
        if user_input is not None:
            return self.async_external_step_done(
                next_step_id="statistics_exported"
            )
        url = await self._async_external_panel_url(
            f"export_flow={self.flow_id}"
        )
        return self.async_external_step(step_id="export_statistics", url=url)

    async def async_step_statistics_exported(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Finish a config flow which was used only for exporting data."""
        return self.async_abort(reason="statistics_exported")

    async def _async_external_panel_url(self, query: str) -> str:
        """Return an absolute URL for one authenticated panel mode."""
        await async_register_import_ui(self.hass)
        request = http.current_request.get()
        if request is not None and (
            frontend_base := request.headers.get(_HEADER_FRONTEND_BASE)
        ):
            self._frontend_base = frontend_base
        if self._frontend_base is None:
            raise RuntimeError("The Home Assistant frontend base URL is unavailable")
        return f"{self._frontend_base.rstrip('/')}/{DOMAIN}?{query}"

    async def async_step_unit(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Choose the new meter's primary unit and its gas factors when applicable."""
        meter_type = self._meter_data[CONF_METER_TYPE]
        is_gas = meter_type == METER_TYPE_GAS
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                if is_gas:
                    gas_conversion = GasConversion.from_input(user_input)
                    self._meter_data.update(gas_conversion.as_input())
            except CsvTransferError as err:
                errors["base"] = err.code
            else:
                self._meter_data[CONF_UNIT] = user_input[CONF_UNIT]
                return await self.async_step_vision()

        defaults = user_input or {}
        default_unit = UNIT_LITERS if meter_type == METER_TYPE_WATER else UNIT_KWH
        fields: dict[vol.Marker, Any] = {
            vol.Required(
                CONF_UNIT, default=defaults.get(CONF_UNIT, default_unit)
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(METER_UNITS[meter_type]),
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        }
        if is_gas:
            fields.update(_gas_conversion_fields({}))
        return self.async_show_form(
            step_id="unit", data_schema=vol.Schema(fields), errors=errors
        )

    async def async_step_vision(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Configure optional photo recognition for this meter."""
        errors: dict[str, str] = {}
        if user_input is not None:
            vision_data = _normalize_vision_input(user_input)
            errors = _vision_input_errors(vision_data)
            if not errors:
                self._meter_data.update(vision_data)
                return await self._async_create_meter()

        defaults = {
            CONF_VISION_COMPRESS_IMAGE: DEFAULT_VISION_COMPRESS_IMAGE,
            CONF_VISION_MODEL: DEFAULT_VISION_MODEL,
            CONF_VISION_PROMPT: DEFAULT_VISION_PROMPT,
        }
        if user_input is not None:
            defaults.update(user_input)
        return self.async_show_form(
            step_id="vision",
            data_schema=_vision_schema(defaults),
            errors=errors,
        )

    async def async_step_vehicle(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Rename or finalize a vehicle and restrict CSV imports to editable vehicles."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        line = ""
        name = entry.title
        finalized = entry.data.get(CONF_FINALIZED, False)
        requested = finalized
        file_id = None
        if user_input is not None:
            await self.async_set_unique_id(entry.unique_id)
            self._abort_if_unique_id_mismatch()
            name = user_input[CONF_NAME]
            requested = user_input.get(CONF_FINALIZED, finalized)
            file_id = user_input.get("fuel_csv")
            if not file_id:
                updates = {CONF_NAME: name}
                if requested != finalized:
                    updates[CONF_FINALIZED] = requested
                return self.async_update_reload_and_abort(
                    entry,
                    title=name,
                    data_updates=updates,
                    reload_even_if_entry_is_unchanged=False,
                )
        if file_id and (finalized or requested):
            errors["base"] = "vehicle_finalized"
        elif file_id:
            try:
                readings = await self.hass.async_add_executor_job(
                    partial(read_uploaded_fuel_csv, self.hass, file_id, existing=True)
                )
                meter = self.hass.data[DOMAIN].get(entry.entry_id)
                if not isinstance(meter, FuelMeter):
                    raise CsvTransferError("fuel_csv_unavailable", "")
                counts = await meter.async_import_readings(readings)
            except CsvTransferError as err:
                errors["fuel_csv"] = err.code
                line = str(err)
            except ReadingError as err:
                if err.translation_key == "meter_finalized":
                    errors["base"] = "vehicle_finalized"
                elif err.translation_key in {"fuel_csv_ambiguous", "fuel_history_too_long"}:
                    errors["fuel_csv"] = err.translation_key
                else:
                    errors["fuel_csv"] = "fuel_csv_readings"
            except (ValueError, OverflowError):
                errors["fuel_csv"] = "fuel_csv_readings"
            else:
                if name != entry.title:
                    self.hass.config_entries.async_update_entry(
                        entry, title=name, data={**entry.data, CONF_NAME: name}
                    )
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(
                    reason="fuel_csv_imported",
                    description_placeholders={
                        key: str(value) for key, value in counts.items()
                    },
                )
        fields: dict[vol.Marker, Any] = {
            vol.Required(CONF_NAME, default=name): str,
            vol.Optional(CONF_FINALIZED, default=requested): bool,
        }
        if not finalized:
            fields[vol.Optional("fuel_csv")] = _FUEL_CSV_SELECTOR
        return self.async_show_form(
            step_id="vehicle",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"line": line},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Route vehicle changes or update a utility meter's settings and finalization."""
        entry = self._get_reconfigure_entry()
        if entry.data[CONF_METER_TYPE] == METER_TYPE_FUEL:
            return await self.async_step_vehicle(user_input)
        is_gas = entry.data.get(CONF_METER_TYPE) == METER_TYPE_GAS
        errors: dict[str, str] = {}
        if user_input is not None:
            updates = _normalize_vision_input(user_input)
            updates[CONF_FINALIZED] = user_input.get(
                CONF_FINALIZED, entry.data.get(CONF_FINALIZED, False)
            )
            if user_input.get(CONF_CLEAR_VISION_API_TOKEN, False):
                updates[CONF_VISION_API_TOKEN] = ""
            elif not updates[CONF_VISION_API_TOKEN]:
                updates[CONF_VISION_API_TOKEN] = str(
                    entry.data.get(CONF_VISION_API_TOKEN, "")
                )
            errors = _vision_input_errors(updates)
            if is_gas:
                try:
                    gas_conversion = GasConversion.from_input(
                        {**entry.data, **user_input}
                    )
                    updates.update(gas_conversion.as_input())
                except CsvTransferError:
                    errors["base"] = "invalid_gas_conversion"
            if not errors:
                await self.async_set_unique_id(entry.unique_id)
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={**entry.data, **updates},
                )

        defaults = dict(entry.data)
        defaults.setdefault(
            CONF_VISION_COMPRESS_IMAGE, DEFAULT_VISION_COMPRESS_IMAGE
        )
        defaults.setdefault(CONF_VISION_MODEL, DEFAULT_VISION_MODEL)
        defaults.setdefault(CONF_VISION_PROMPT, DEFAULT_VISION_PROMPT)
        if user_input is not None:
            defaults.update(user_input)
            # The form omits the address when the user clears it.
            defaults[CONF_VISION_API_URL] = user_input.get(CONF_VISION_API_URL, "")
        schema = _vision_schema(defaults, reconfigure=True)
        if is_gas:
            gas_defaults = dict(entry.data) if "base" in errors else defaults
            schema = schema.extend(_gas_conversion_fields(gas_defaults))
        schema = schema.extend(
            {
                vol.Optional(
                    CONF_FINALIZED, default=defaults.get(CONF_FINALIZED, False)
                ): bool
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
        )

    async def _async_create_meter(self) -> dict[str, Any]:
        """Create the config entry."""
        meter_id = uuid4().hex
        await self.async_set_unique_id(meter_id)
        self._meter_data[CONF_METER_ID] = meter_id
        if self._import_readings is not None:
            self._meter_data[CONF_IMPORTED_READINGS] = self._import_readings
        if self._import_statistics is not None:
            self._meter_data[CONF_IMPORTED_STATISTICS] = self._import_statistics
        return self.async_create_entry(
            title=self._meter_data[CONF_NAME], data=self._meter_data
        )
