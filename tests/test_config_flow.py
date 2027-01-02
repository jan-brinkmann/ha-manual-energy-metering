"""Regression tests for reconfiguring a meter in Home Assistant."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

try:
    from homeassistant.components.file_upload import FileUploadData
    from homeassistant.components.http import KEY_HASS, KEY_HASS_USER
    from homeassistant.config_entries import (
        SOURCE_RECONFIGURE,
        SOURCE_USER,
        ConfigEntries,
        ConfigEntry,
        ConfigFlowResult,
    )
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.config_validation import custom_serializer
    try:
        from probatio import to_field_list as convert
    except ModuleNotFoundError:
        from voluptuous_serialize import convert

    from custom_components.manual_energy_metering import async_setup_entry
    from custom_components.manual_energy_metering import meter as meter_module
    from custom_components.manual_energy_metering.config_flow import (
        ManualEnergyMeteringConfigFlow,
    )
    from custom_components.manual_energy_metering.const import DOMAIN
    from custom_components.manual_energy_metering.csv_http import (
        CSV_IMPORT_URL,
        CsvImportView,
    )
    from custom_components.manual_energy_metering.csv_transfer import export_meter_csv
    from custom_components.manual_energy_metering.interpolation import Reading
except ModuleNotFoundError as err:
    if err.name != "homeassistant":
        raise
    raise unittest.SkipTest("Home Assistant is required for config flow tests") from err

# Import HTTP test dependencies only after the Home Assistant availability check.
from aiohttp import web
from aiohttp.test_utils import make_mocked_request


def _form_value(form: ConfigFlowResult, name: str) -> Any:
    """Read the initial field value as serialized for the config flow dialog."""
    schema = convert(form["data_schema"], custom_serializer=custom_serializer)
    field = next(field for field in schema if field["name"] == name)
    return field.get("description", {}).get("suggested_value", field.get("default"))


class MeterConfigFlowTests(unittest.IsolatedAsyncioTestCase):
    """Verify configuring and importing meters through the real flow manager."""

    async def asyncSetUp(self) -> None:
        """Register a meter with the real flow manager and stub platform setup."""
        config_dir = self.enterContext(TemporaryDirectory())
        self.hass = HomeAssistant(config_dir)
        self.entries = self.hass.config_entries = ConfigEntries(self.hass, {})
        self.hass.data[DOMAIN] = {}
        self.entry = ConfigEntry(
            data={
                "name": "Electricity",
                "meter_type": "electricity",
                "meter_id": "meter",
                "unit": "kWh",
                "vision_api_url": "http://provider.example:11434",
                "vision_api_token": "stored-token",
                "vision_model": "custom-model",
                "vision_prompt": "Read the displayed value.",
                "vision_compress_image": False,
            },
            discovery_keys=MappingProxyType({}),
            domain=DOMAIN,
            minor_version=1,
            options={},
            source="user",
            subentries_data=None,
            title="Electricity",
            unique_id="meter",
            version=ManualEnergyMeteringConfigFlow.VERSION,
        )
        with patch.object(self.entries, "async_setup"):
            await self.entries.async_add(self.entry)
        self.reload_entry = self.enterContext(
            patch.object(self.entries, "async_schedule_reload")
        )

    async def _open_form(self) -> ConfigFlowResult:
        """Open the reconfigure flow for the test meter."""
        with patch(
            "homeassistant.config_entries._async_get_flow_handler",
            return_value=ManualEnergyMeteringConfigFlow,
        ):
            return await self.entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_RECONFIGURE, "entry_id": self.entry.entry_id},
            )

    async def test_vehicle_creation_and_rename(self) -> None:
        """Create a vehicle without utility settings and preserve its ID on rename."""
        with (
            patch(
                "homeassistant.config_entries._async_get_flow_handler",
                return_value=ManualEnergyMeteringConfigFlow,
            ),
            patch(
                "homeassistant.config_entries._support_single_config_entry_only",
                return_value=False,
            ),
            patch.object(self.entries, "async_setup"),
            patch.object(self.entries, "async_forward_entry_setups"),
        ):
            menu = await self.entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
            flow_id = menu["flow_id"]
            await self.entries.flow.async_configure(flow_id, {"next_step_id": "manual"})
            upload = await self.entries.flow.async_configure(
                flow_id, {"name": "Car", "meter_type": "fuel"}
            )
            self.assertEqual(upload["step_id"], "fuel_import")
            result = await self.entries.flow.async_configure(flow_id, {})
            self.assertEqual(result["type"], "create_entry")
            self.entry = result["result"]
            self.assertEqual(self.entry.data["unit"], "km")
            await async_setup_entry(self.hass, self.entry)
            meter = self.entry.runtime_data
            await meter.async_add_reading(
                100, datetime(2026, 1, 1, tzinfo=UTC),
                fields={"liters": 20, "trip_distance": 250},
            )
            form = await self._open_form()
            self.assertEqual(form["step_id"], "vehicle")
            await self.entries.flow.async_configure(form["flow_id"], {"name": "My car"})
            await async_setup_entry(self.hass, self.entry)
            self.assertEqual(self.entry.runtime_data.name, "My car")
            self.assertEqual(self.entry.runtime_data.readings, meter.readings)

    async def test_vehicle_finalization_is_reversible(self) -> None:
        """Hide imports while locked and require a separate save to change the lock."""
        self.entries.async_update_entry(
            self.entry,
            title="Car",
            data={"name": "Car", "meter_type": "fuel", "meter_id": "meter", "unit": "km"},
        )
        form = await self._open_form()
        self.assertIs(_form_value(form, "finalized"), False)
        self.assertIn("fuel_csv", form["data_schema"].schema)
        with patch(
            "custom_components.manual_energy_metering.config_flow.read_uploaded_fuel_csv"
        ) as read_csv:
            form = await self.entries.flow.async_configure(
                form["flow_id"],
                {"name": "Car", "fuel_csv": uuid4().hex, "finalized": True},
            )
            self.assertEqual(form["errors"], {"base": "vehicle_finalized"})
            read_csv.assert_not_called()
        self.assertFalse(self.entry.data.get("finalized", False))
        for finalized in (True, False):
            result = await self.entries.flow.async_configure(
                form["flow_id"], {"name": "Car", "finalized": finalized}
            )
            self.assertEqual(result["reason"], "reconfigure_successful")
            self.assertIs(self.entry.data["finalized"], finalized)
            form = await self._open_form()
            self.assertIs(_form_value(form, "finalized"), finalized)
            self.assertEqual("fuel_csv" in form["data_schema"].schema, not finalized)
        self.assertEqual(self.reload_entry.call_count, 2)

    async def test_vehicle_csv_import(self) -> None:
        """Retry an invalid upload and preserve a corrected time during CSV enrichment."""
        uploads = self.hass.data["file_upload"] = FileUploadData(
            Path(self.enterContext(TemporaryDirectory())), {}
        )

        def upload(content: str) -> str:
            """Register a temporary CSV using the same file ID as the file selector."""
            file_id = uuid4().hex
            uploads.files[file_id] = "fuel.csv"
            uploads.file_dir(file_id).mkdir()
            uploads.file_path(file_id).write_text(content, encoding="utf-8-sig")
            return file_id

        header = "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Währung;Tankart;Kraftstoff;Bemerkung\n"
        with (
            patch(
                "homeassistant.config_entries._async_get_flow_handler",
                return_value=ManualEnergyMeteringConfigFlow,
            ),
            patch(
                "homeassistant.config_entries._support_single_config_entry_only",
                return_value=False,
            ),
            patch.object(self.entries, "async_setup"),
            patch.object(self.entries, "async_forward_entry_setups"),
        ):
            menu = await self.entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
            flow_id = menu["flow_id"]
            await self.entries.flow.async_configure(flow_id, {"next_step_id": "manual"})
            form = await self.entries.flow.async_configure(
                flow_id, {"name": "Car", "meter_type": "fuel"}
            )
            self.assertEqual(form["step_id"], "fuel_import")
            invalid = upload(header + "01.03.2025;1300;300;20;40;USD;1;7;\n")
            retry = await self.entries.flow.async_configure(flow_id, {"fuel_csv": invalid})
            self.assertEqual(retry["errors"], {"fuel_csv": "fuel_csv_currency"})
            self.assertEqual(retry["description_placeholders"]["line"], "2")
            self.assertFalse(uploads.has_file(invalid))
            valid = upload(
                header
                + '01.03.2025;1500;200;10,5;17,20;EUR;1;20;"ignored; 1,50 Tage seit dem letzten Tankvorgang"\n'
                + "01.03.2025;1300;;20,00;40;EUR;2;7;\n"
                + "01.02.2025;1000;;;;EUR;3;7;\n"
            )
            result = await self.entries.flow.async_configure(flow_id, {"fuel_csv": valid})
            self.assertEqual(result["type"], "create_entry")
            entry = result["result"]
            self.assertFalse(uploads.has_file(valid))
            self.assertNotIn("fuel_csv", entry.data)
            self.assertNotIn("ignored", str(entry.data))
            await async_setup_entry(self.hass, entry)
            self.assertNotIn("_imported_readings", entry.data)
            readings = entry.runtime_data.readings
            self.assertEqual([item.value for item in readings], [1000, 1300, 1500])
            self.assertEqual(readings[2].timestamp - readings[1].timestamp, timedelta(minutes=1))
            self.assertEqual(readings[2].days_since_last_refueling, 1.5)
            self.assertFalse(readings[2].days_automatic)
            self.assertIsNone(readings[0].liters)
            self.assertIsNone(readings[0].price_per_liter)
            self.assertEqual(readings[1].distance, 300)
            self.assertFalse(readings[1].full_tank)
            self.assertTrue(readings[2].full_tank)
            self.assertEqual([r.consumption for r in readings], [None, 6.1, 6.1])
            self.assertEqual(readings[1].fuel_type, "Super")
            self.assertEqual(readings[2].fuel_type, "E10")
            self.assertEqual(readings[2].total_liters, 30.5)
            self.assertEqual(readings[2].total_amount, 57.20)
            self.assertEqual(readings[2].total_distance, 500)
            self.assertEqual(readings[2].average_consumption, 6.1)
            await async_setup_entry(self.hass, entry)
            self.assertEqual(entry.runtime_data.readings, readings)
            self.entry = entry
            form = await self._open_form()
            invalid = upload("Datum;Km-Stand;Spritmenge\n02.03.2025;900;20\n")
            retry = await self.entries.flow.async_configure(
                form["flow_id"], {"name": "Other", "fuel_csv": invalid}
            )
            self.assertEqual(retry["errors"], {"fuel_csv": "fuel_csv_readings"})
            self.assertEqual(entry.title, "Car")
            self.assertEqual(entry.runtime_data.readings, readings)
            self.assertFalse(uploads.has_file(invalid))
            excessive = upload("Datum;Teil-Km;Spritmenge\n02.03.2145;300;20\n")
            retry = await self.entries.flow.async_configure(
                retry["flow_id"], {"name": "Other", "fuel_csv": excessive}
            )
            self.assertEqual(retry["errors"], {"fuel_csv": "fuel_history_too_long"})
            self.assertEqual(entry.runtime_data.readings, readings)
            self.assertEqual(entry.title, "Car")
            partial = upload("Datum;Teil-Km;Spritmenge\n02.03.2025;300;20\n")
            result = await self.entries.flow.async_configure(
                retry["flow_id"], {"name": "Car", "fuel_csv": partial}
            )
            self.assertEqual(result["reason"], "fuel_csv_imported")
            receipt = entry.runtime_data.latest_reading
            self.assertIsNone(receipt.amount)
            self.assertFalse(uploads.has_file(partial))
            corrected_time = receipt.timestamp + timedelta(hours=6, minutes=47, seconds=23)
            await entry.runtime_data.async_update_reading(
                receipt.timestamp,
                None,
                corrected_time,
                fields={"trip_distance": 300, "liters": 20},
            )
            form = await self._open_form()
            ambiguous = upload("Datum;Km-Stand;Spritmenge;Kosten\n02.03.2025;1900;20;40\n")
            retry = await self.entries.flow.async_configure(
                form["flow_id"], {"name": "Car", "fuel_csv": ambiguous}
            )
            self.assertEqual(retry["errors"], {"fuel_csv": "fuel_csv_ambiguous"})
            self.assertIsNone(entry.runtime_data.latest_reading.amount)
            complete = upload(
                "Datum;Teil-Km;Spritmenge;Kosten;Bemerkung\n"
                "02.03.2025;300;20;30;Tage seit dem letzten Tankvorgang: 2.25\n"
            )
            result = await self.entries.flow.async_configure(
                retry["flow_id"], {"name": "Car", "fuel_csv": complete}
            )
            self.assertEqual(
                result["description_placeholders"], {"added": "0", "updated": "1", "unchanged": "0"}
            )
            self.assertEqual(len(entry.runtime_data.readings), 4)
            self.assertEqual(entry.runtime_data.latest_reading.timestamp, corrected_time)
            self.assertEqual(entry.runtime_data.latest_reading.amount, 30)
            self.assertEqual(entry.runtime_data.latest_reading.total_amount, 87.20)
            self.assertEqual(entry.runtime_data.latest_reading.days_since_last_refueling, 2.25)
            self.assertNotIn("fuel_csv", entry.data)
            self.reload_entry.assert_not_called()
            await async_setup_entry(self.hass, entry)
            self.assertEqual(entry.runtime_data.latest_reading.timestamp, corrected_time)
            self.assertEqual(entry.runtime_data.latest_reading.amount, 30)
            self.assertEqual(entry.runtime_data.latest_reading.days_since_last_refueling, 2.25)

    async def test_cleared_address_stays_empty_on_reopen(self) -> None:
        """Persist the cleared address when the dialog omits the empty field."""
        form = await self._open_form()
        self.assertEqual(
            _form_value(form, "vision_api_url"), self.entry.data["vision_api_url"]
        )
        self.assertEqual(_form_value(form, "vision_api_token"), "")

        result = await self.entries.flow.async_configure(
            form["flow_id"],
            {
                "vision_model": self.entry.data["vision_model"],
                "vision_prompt": self.entry.data["vision_prompt"],
                "vision_compress_image": False,
            },
        )

        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(self.entry.data["vision_api_url"], "")
        self.assertEqual(self.entry.data["vision_api_token"], "stored-token")
        self.assertEqual(self.entry.data["vision_model"], "custom-model")
        self.assertEqual(self.entry.data["vision_prompt"], "Read the displayed value.")
        self.assertIs(self.entry.data["vision_compress_image"], False)
        self.reload_entry.assert_called_once_with(self.entry.entry_id)
        self.assertEqual(_form_value(await self._open_form(), "vision_api_url"), "")

    async def test_finalization_can_be_reversed(self) -> None:
        """Reopen the form after each change and check the stored switch state."""
        form = await self._open_form()
        self.assertIs(_form_value(form, "finalized"), False)
        for finalized in (True, False):
            result = await self.entries.flow.async_configure(
                form["flow_id"],
                {
                    "finalized": finalized,
                    "vision_api_url": self.entry.data["vision_api_url"],
                    "vision_model": self.entry.data["vision_model"],
                    "vision_prompt": self.entry.data["vision_prompt"],
                    "vision_compress_image": False,
                },
            )
            self.assertEqual(result["reason"], "reconfigure_successful")
            self.assertIs(self.entry.data["finalized"], finalized)
            form = await self._open_form()
            self.assertIs(_form_value(form, "finalized"), finalized)
        self.assertEqual(self.reload_entry.call_count, 2)

    async def test_gas_reconfiguration_is_independent_of_secondary_range(self) -> None:
        """Allow valid gas factors even when a selected statistic would overflow."""
        self.entries.async_update_entry(
            self.entry, data={**self.entry.data, "meter_type": "gas", "unit": "m³"}
        )
        meter = self.entry.runtime_data = meter_module.ManualEnergyMetering(
            self.hass, self.entry, self.entry.title
        )
        start = datetime(2026, 1, 1, tzinfo=UTC)
        with patch.object(meter_module, "get_instance"):
            await meter.async_add_reading(10, start)
            await meter.async_add_reading(30, start + timedelta(hours=1))
            await meter.async_set_converted_statistics(True)

        form = await self._open_form()
        result = await self.entries.flow.async_configure(
            form["flow_id"],
            {
                "vision_model": self.entry.data["vision_model"],
                "vision_prompt": self.entry.data["vision_prompt"],
                "gas_calorific_value": 1e307,
                "gas_correction_factor": 1,
            },
        )
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(self.entry.data["gas_calorific_value"], 1e307)
        self.assertEqual(self.entry.data["unit"], "m³")
        self.assertEqual(meter.latest_reading.value, 30)

    async def test_retry_keeps_address_and_token_removal(self) -> None:
        """Keep both deletion choices after another field fails validation."""
        form = await self._open_form()
        retry = await self.entries.flow.async_configure(
            form["flow_id"],
            {"vision_prompt": "   ", "clear_vision_api_token": True},
        )

        self.assertEqual(retry["errors"], {"vision_prompt": "required"})
        self.assertEqual(_form_value(retry, "vision_api_url"), "")
        self.assertIs(_form_value(retry, "clear_vision_api_token"), True)
        self.assertEqual(
            self.entry.data["vision_api_url"], "http://provider.example:11434"
        )
        self.assertEqual(self.entry.data["vision_api_token"], "stored-token")

        result = await self.entries.flow.async_configure(
            retry["flow_id"], {"vision_prompt": "Read the displayed value."}
        )

        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(self.entry.data["vision_api_url"], "")
        self.assertEqual(self.entry.data["vision_api_token"], "")

    async def test_csv_import_creates_a_separate_meter_in_the_selected_unit(self) -> None:
        """Convert an exported reading into the new entry's primary unit and store it."""
        timestamp = datetime(2026, 1, 1, tzinfo=UTC)
        content = export_meter_csv(
            "Electricity", "electricity", "kWh", [Reading(timestamp, 2)]
        )

        async def csv_chunks(_size: int):
            """Yield the downloaded CSV bytes, including its UTF-8 BOM."""
            yield content.encode("utf-8")

        with (
            patch(
                "homeassistant.config_entries._async_get_flow_handler",
                return_value=ManualEnergyMeteringConfigFlow,
            ),
            patch(
                "homeassistant.config_entries._support_single_config_entry_only",
                return_value=False,
            ),
            patch.object(
                ManualEnergyMeteringConfigFlow,
                "_async_external_panel_url",
                new_callable=AsyncMock,
                return_value="https://example.test/import",
            ),
            patch.object(self.entries, "async_setup"),
            patch.object(self.entries, "async_forward_entry_setups"),
            patch.object(meter_module, "get_instance"),
        ):
            menu = await self.entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_USER}
            )
            flow_id = menu["flow_id"]
            external = await self.entries.flow.async_configure(
                flow_id, {"next_step_id": "import_csv"}
            )
            self.assertEqual(external["type"], "external")
            app = web.Application()
            app[KEY_HASS] = self.hass
            request = make_mocked_request(
                "POST",
                f"{CSV_IMPORT_URL}?flow_id={flow_id}&name=Electricity+in+MJ&unit=MJ",
                app=app,
                payload=SimpleNamespace(iter_chunked=csv_chunks),
            )
            request[KEY_HASS_USER] = SimpleNamespace(is_admin=True)
            accepted = await CsvImportView().post(request)
            self.assertEqual(accepted.status, 200, accepted.text)
            self.assertEqual(json.loads(accepted.text)["unit"], "MJ")
            vision = await self.entries.flow.async_configure(flow_id)
            self.assertEqual(vision["step_id"], "vision")
            result = await self.entries.flow.async_configure(flow_id, {})
            imported_entry = result["result"]
            self.assertNotEqual(imported_entry.unique_id, self.entry.unique_id)
            self.assertEqual(self.entry.data["unit"], "kWh")
            await async_setup_entry(self.hass, imported_entry)

        imported = imported_entry.runtime_data
        self.assertEqual(imported.unit, "MJ")
        self.assertEqual(len(imported.readings), 1)
        self.assertEqual(imported.latest_reading.timestamp, timestamp)
        self.assertAlmostEqual(imported.latest_reading.value, 7.2)
        self.assertNotEqual(imported.statistic_id, f"{DOMAIN}:{self.entry.unique_id}")
