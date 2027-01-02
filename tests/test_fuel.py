"""Verify refueling calculations, persistence and dated vehicle sensor history."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import unittest
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

try:
    from homeassistant import loader
    from homeassistant.bootstrap import async_from_config_dict
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.db_schema import Statistics, StatisticsMeta
    from homeassistant.components.recorder.history import get_significant_states
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.components.recorder.websocket_api import (
        ws_handle_get_statistics_during_period,
    )
    from homeassistant.config_entries import (
        ConfigEntry,
        ConfigEntryDisabler,
        ConfigEntryState,
    )
    from homeassistant.core import HomeAssistant
    from homeassistant.exceptions import ServiceValidationError
    from homeassistant.helpers import device_registry, entity_platform, entity_registry
    from sqlalchemy import select

    from custom_components import manual_energy_metering as integration
    from custom_components.manual_energy_metering import sensor as sensor_platform
    from custom_components.manual_energy_metering.const import DOMAIN
    from custom_components.manual_energy_metering.csv_transfer import CsvTransferError
    from custom_components.manual_energy_metering.fuel import (
        MAX_FUEL_HISTORY_YEARS,
        FuelMeter,
    )
    from custom_components.manual_energy_metering.fuel_csv import (
        export_fuel_csv,
        parse_fuel_csv,
    )
    from custom_components.manual_energy_metering.fuel_fleet import (
        DATA_FLEET,
        _combined_history,
    )
    from custom_components.manual_energy_metering.fuel_history import (
        _changed_hours,
        _hourly_value,
    )
    from custom_components.manual_energy_metering.interpolation import Reading
    from custom_components.manual_energy_metering.meter import ReadingError
    from custom_components.manual_energy_metering.websocket_api import (
        _meter_payload,
        websocket_add_reading,
        websocket_card_add_reading,
        websocket_export_readings,
        websocket_fleet_history,
        websocket_list_readings,
        websocket_update_reading,
    )
except ModuleNotFoundError as err:
    if err.name != "homeassistant":
        raise
    raise unittest.SkipTest("Home Assistant is required for vehicle tests") from err

_DATA = {"meter_id": "car", "meter_type": "fuel", "unit": "km"}
_RECEIPT = {"liters": 40, "amount": 68.40, "fuel_type": "Super E5"}
_START = datetime(2026, 1, 1, tzinfo=UTC)
_HOUR = timedelta(hours=1)


class FuelCsvTests(unittest.TestCase):
    """Verify vehicle export parsing independently of the upload dialog."""

    def test_local_dates_and_column_aliases(self) -> None:
        """Retain same-day purchases in mileage order and ignore unrelated columns."""
        content = (
            "Kraftstoff;Datum;Tachostand;Distanz;Spritmenge;Gesamtkosten;Währung;Tankart;Verbrauch\n"
            "26;31.03.2024;1400;120;12.50;20,25;EUR;1;999\n"
            "1;31.03.2024;1300;300;24;36;EUR;2;999\n"
            "7;30.03.2024;1000;0;0;0;EUR;3;\n"
            "7;29.03.2024;800;;30;45;EUR;0;\n"
        )
        with patch(
            "homeassistant.util.dt.get_default_time_zone",
            return_value=ZoneInfo("Europe/Berlin"),
        ):
            start, first, second = parse_fuel_csv(content)
        self.assertEqual(start.timestamp, datetime(2024, 3, 30, 11, tzinfo=UTC))
        self.assertEqual(first.timestamp, datetime(2024, 3, 31, 10, tzinfo=UTC))
        self.assertEqual(second.timestamp, first.timestamp + timedelta(minutes=1))
        self.assertIsNone(first.days_since_last_refueling)
        self.assertAlmostEqual(second.days_since_last_refueling, 1 / 1440)
        self.assertEqual(first.fuel_type, "Diesel")
        self.assertEqual(second.fuel_type, "HVO100")
        self.assertEqual(second.total_distance, 420)
        self.assertEqual(second.total_amount, 56.25)
        self.assertIsNone(start.cost_per_100km)
        self.assertAlmostEqual(first.cost_per_100km, 5625 / 420)
        self.assertEqual(second.cost_per_100km, first.cost_per_100km)
        self.assertAlmostEqual(second.price_per_liter, 20.25 / 12.5)
        self.assertIsNone(start.average_price_per_liter)
        self.assertIsNone(start.average_cost_per_100km)
        self.assertAlmostEqual(second.average_price_per_liter, 56.25 / 36.5)
        self.assertAlmostEqual(second.average_cost_per_100km, 5625 / 420)
        self.assertNotIn("full_tank", start.as_dict())
        self.assertFalse(first.full_tank)
        self.assertTrue(second.full_tank)
        self.assertAlmostEqual(first.consumption, 3650 / 420)
        self.assertEqual(first.consumption, second.consumption)
        self.assertAlmostEqual(second.average_consumption, 3650 / 420)

    def test_export_and_reimport(self) -> None:
        """Round-trip the full export layout, local times, optional fields and fuel grades."""
        with patch(
            "homeassistant.util.dt.get_default_time_zone",
            return_value=ZoneInfo("Europe/Berlin"),
        ):
            readings = parse_fuel_csv(
                "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Tankart;Kraftstoff;Bemerkung\n"
                "30.03.2024;1000;;;;3;7;23:41\n"
                "31.03.2024;1300;;24,125;36;2;1;00:05\n"
                '31.03.2024;1400;100;12,5;0;1;"Eigene Sorte; ""E5""";18:47\n'
                "01.04.2024;;150;10;;1;;06:23\n"
            )
            content = export_fuel_csv(readings)
            self.assertEqual(parse_fuel_csv(content), readings)
            self.assertEqual(parse_fuel_csv(content.replace(" Uhr", "")), readings)
        self.assertEqual(
            readings[1].timestamp, datetime(2024, 3, 30, 23, 5, tzinfo=UTC)
        )
        self.assertEqual(
            readings[2].timestamp, datetime(2024, 3, 31, 16, 47, tzinfo=UTC)
        )
        self.assertIn(';36,00;"EUR";2;;;;1;"00:05 Uhr";', content)
        self.assertIn(';"";3;;;;7;"23:41 Uhr";', content)
        reader = csv.DictReader(
            io.StringIO(content.removeprefix("\ufeff")), delimiter=";"
        )
        self.assertEqual(
            ";".join(reader.fieldnames),
            "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Währung;Tankart;Reifen;Strecken;"
            "Fahrweise;Kraftstoff;Bemerkung;Verbrauch;BC-Verbrauch;BC-Spritmenge;"
            "BC-Geschwindigkeit;Tankstelle;Land;Großraum;Ort;Breitengrad;Längengrad",
        )
        rows = list(reader)
        self.assertEqual(
            [row["Bemerkung"] for row in rows],
            ["06:23 Uhr", "18:47 Uhr", "00:05 Uhr", "23:41 Uhr"],
        )
        self.assertEqual([row["Tankart"] for row in rows], ["1", "1", "2", "3"])
        self.assertEqual(rows[1]["Kosten"], "0,00")
        self.assertEqual(rows[2]["Spritmenge"], "24,125")
        self.assertEqual(rows[2]["Kraftstoff"], "1")
        self.assertEqual(rows[2]["Teil-Km"], "")
        self.assertEqual(rows[0]["Km-Stand"], "")
        self.assertEqual(rows[0]["Kosten"], "")
        used = {
            "Datum",
            "Km-Stand",
            "Teil-Km",
            "Spritmenge",
            "Kosten",
            "Währung",
            "Tankart",
            "Kraftstoff",
            "Bemerkung",
        }
        self.assertTrue(
            all(
                not value
                for row in rows
                for key, value in row.items()
                if key not in used
            )
        )

    def test_export_only_differing_day_intervals(self) -> None:
        """Compare full timestamps before truncating seconds and preserve explicit days."""
        fields = {"liters": 10, "trip_distance": 100}
        readings = FuelMeter.parse_readings([
            {"timestamp": _START - _HOUR, "value": 1000, "initial": True},
            {
                "timestamp": _START + timedelta(seconds=15),
                "days_since_last_refueling": 1,
                **fields,
            },
            {
                "timestamp": _START + timedelta(hours=36, seconds=15),
                "days_since_last_refueling": 1.5,
                **fields,
            },
            {
                "timestamp": _START + timedelta(hours=72, seconds=45),
                "days_since_last_refueling": 1.5,
                **fields,
            },
            {
                "timestamp": _START + timedelta(days=4),
                "days_since_last_refueling": 0,
                **fields,
            },
            {
                "timestamp": _START + timedelta(days=5),
                "days_since_last_refueling": 2.12345,
                **fields,
            },
            {"timestamp": _START + timedelta(days=6), **fields},
        ])
        with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", new=UTC):
            content = export_fuel_csv(readings)
            restored = parse_fuel_csv(content)
        reader = csv.DictReader(io.StringIO(content.removeprefix("\ufeff")), delimiter=";")
        self.assertEqual(
            [row["Bemerkung"] for row in reader],
            [
                "00:00 Uhr",
                "00:00 Uhr; 2,12345 Tage seit dem letzten Tankvorgang",
                "00:00 Uhr; 0,00 Tage seit dem letzten Tankvorgang",
                "00:00 Uhr; 1,50 Tage seit dem letzten Tankvorgang",
                "12:00 Uhr",
                "00:00 Uhr; 1,00 Tag seit dem letzten Tankvorgang",
                "23:00 Uhr",
            ],
        )
        self.assertEqual(
            [row.days_since_last_refueling for row in restored],
            [None, 1, 1.5, 1.5, 0, 2.12345, 1],
        )
        self.assertEqual(
            [row.days_automatic for row in restored[1:]], [False, True, False, False, False, True]
        )

    def test_day_intervals_in_free_text(self) -> None:
        """Read both decimal separators, ignore unrelated text and derive missing intervals."""
        content = (
            "Datum;Teil-Km;Spritmenge;Bemerkung\n"
            "01.01.2026;100;10;12:00 Uhr\n"
            '02.01.2026;100;10;"Beleg 4711; um 18:47 Uhr getankt, 2,5 Tage seit dem letzten Tankvorgang."\n'
            "03.01.2026;100;10;Tage seit dem letzten Tankvorgang: 1.25\n"
            "04.01.2026;100;10;12:00 Uhr nach 3 Tagen Urlaub\n"
            "05.01.2026;100;10;0,5 Tage\n"
            "06.01.2026;100;10;1 Tag seit dem letzten Tanken (1,0 Tage)\n"
        )
        first, second, third, fourth, fifth, sixth = parse_fuel_csv(content)
        self.assertIsNone(first.days_since_last_refueling)
        self.assertEqual(second.days_since_last_refueling, 2.5)
        self.assertEqual(third.days_since_last_refueling, 1.25)
        self.assertTrue(fourth.days_automatic)
        self.assertEqual(fourth.days_since_last_refueling, 1)
        self.assertEqual(fifth.days_since_last_refueling, 0.5)
        self.assertEqual(sixth.days_since_last_refueling, 1)
        self.assertEqual(sixth.average_days_since_last_refueling, 1.25)

    def test_invalid_day_intervals_in_remark(self) -> None:
        """Report the line of a negative or ambiguous interval instead of guessing."""
        for remark in ("-1,5 Tage seit dem letzten Tankvorgang", "2 Tage, 3 Tage"):
            with self.subTest(remark=remark), self.assertRaises(CsvTransferError) as error:
                parse_fuel_csv(
                    "Datum;Teil-Km;Spritmenge;Bemerkung\n"
                    "01.01.2026;100;10;12:00 Uhr\n"
                    f"02.01.2026;100;10;{remark}\n"
                )
            self.assertEqual(error.exception.code, "fuel_csv_invalid_days")
            self.assertEqual(str(error.exception), "3")

    def test_remarks_and_missing_times(self) -> None:
        """Keep ordinary remarks and date-only rows compatible with explicit local times."""
        content = (
            "Datum;Km-Stand;Teil-Km;Spritmenge;Bemerkung\n"
            "01.01.2026;1000;100;10;Nürburgring\n"
            "01.01.2026;1100;100;12;\n"
            "01.01.2026;1200;200;20;12:00\n"
            "01.01.2026;1400;200;20;Uhrzeit: 18:47\n"
        )
        with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", new=UTC):
            first, earlier, second, third = parse_fuel_csv(content)
        self.assertEqual(first.timestamp, _START + timedelta(hours=11, minutes=58))
        self.assertEqual(earlier.timestamp, _START + timedelta(hours=11, minutes=59))
        self.assertEqual(second.timestamp, _START + 12 * _HOUR)
        self.assertEqual(third.timestamp, _START + timedelta(hours=18, minutes=47))
        with self.assertRaises(CsvTransferError) as error:
            parse_fuel_csv(content.replace("18:47", "25:61"))
        self.assertEqual(error.exception.code, "fuel_csv_invalid")
        self.assertEqual(str(error.exception), "5")

    def test_times_in_free_text_remarks(self) -> None:
        """Use embedded local times and ignore numbers embedded in receipt IDs."""
        content = (
            "Datum;Teil-Km;Spritmenge;Bemerkung\n"
            "01.01.2026;100;10;Beleg 123:45\n"
            '02.01.2026;100;10;"Rückfahrt; um 18:47 Uhr getankt"\n'
            "03.01.2026;100;10;An der Autobahn (9:05) vollgetankt\n"
            "04.01.2026;100;10;Uhrzeit:00:05 Uhr, Beleg von 0:05\n"
        )
        with patch(
            "homeassistant.util.dt.get_default_time_zone",
            return_value=ZoneInfo("Europe/Berlin"),
        ):
            first, second, third, fourth = parse_fuel_csv(content)
        self.assertFalse(first.time_from_csv)
        self.assertEqual(first.timestamp, datetime(2026, 1, 1, 11, tzinfo=UTC))
        self.assertEqual(second.timestamp, datetime(2026, 1, 2, 17, 47, tzinfo=UTC))
        self.assertEqual(third.timestamp, datetime(2026, 1, 3, 8, 5, tzinfo=UTC))
        self.assertEqual(fourth.timestamp, datetime(2026, 1, 3, 23, 5, tzinfo=UTC))

    def test_conflicting_times_in_remark(self) -> None:
        """Report the CSV line when the remark contains two distinct times."""
        with self.assertRaises(CsvTransferError) as error:
            parse_fuel_csv(
                "Datum;Teil-Km;Spritmenge;Bemerkung\n"
                "01.01.2026;100;10;Zwischen 18:47 Uhr und 19:00 Uhr\n"
            )
        self.assertEqual(error.exception.code, "fuel_csv_multiple_times")
        self.assertEqual(str(error.exception), "2")

    def test_multiple_receipts_in_one_minute(self) -> None:
        """Retain distinct receipts and their order when the export omits seconds."""
        readings = FuelMeter.parse_readings(
            [
                {
                    "timestamp": _START + timedelta(seconds=15),
                    "liters": 10,
                    "trip_distance": 100,
                    "amount": 20,
                    "full_tank": False,
                },
                {
                    "timestamp": _START + timedelta(seconds=45),
                    "liters": 20,
                    "trip_distance": 0,
                    "amount": 38,
                    "full_tank": True,
                },
            ]
        )
        restored = parse_fuel_csv(export_fuel_csv(readings))
        self.assertEqual([row.amount for row in restored], [20, 38])
        self.assertEqual(
            [row.timestamp for row in restored], [_START, _START + timedelta(seconds=1)]
        )
        self.assertEqual([row.consumption for row in restored], [30, 30])
        self.assertEqual(restored[1].days_since_last_refueling, 1 / 86400)

    def test_invalid_export(self) -> None:
        """Reject an invalid file atomically, including a bad row after a valid one."""
        header = "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Währung;Tankart;Kraftstoff\n"
        first = "01.03.2025;1000;100;10;20;EUR;1;7\n"
        for row, code in (
            ("31.02.2025;1200;200;10;20;EUR;1;7", "fuel_csv_invalid"),
            ("02.03.2025;1200;200;10;20;EUR;1;999", "fuel_csv_fuel_type"),
            ("02.03.2025;1200;200;10;20;CHF;1;7", "fuel_csv_currency"),
            ("02.03.2025;1200;200;10;20;EUR;1", "fuel_csv_invalid"),
            ("02.03.2025;1200;200;10;20,999;EUR;1;7", "fuel_csv_readings"),
            ("02.03.2025;900;200;10;20;EUR;1;7", "fuel_csv_readings"),
        ):
            with self.subTest(row=row), self.assertRaises(CsvTransferError) as error:
                parse_fuel_csv(header + first + row)
            self.assertEqual(error.exception.code, code)


    def test_csv_rejects_excessive_history(self) -> None:
        """Reject a mistyped year before an import can schedule millions of hourly rows."""
        content = (
            "Datum;Km-Stand;Teil-Km;Spritmenge\n"
            "01.01.0025;1000;100;10\n"
            "01.01.2025;1200;200;20\n"
        )
        with self.assertRaises(CsvTransferError) as error:
            parse_fuel_csv(content)
        self.assertEqual(error.exception.code, "fuel_history_too_long")


class FuelMeterTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the saved inputs and derived values independently of the recorder."""

    async def asyncSetUp(self) -> None:
        """Create a vehicle using a temporary Home Assistant storage directory."""
        self.hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        self.entry = SimpleNamespace(data=_DATA)
        self.meter = FuelMeter(self.hass, self.entry, "Car")

    async def test_backfill_finalized_refuelings_once(self) -> None:
        """Persist missing days once, excluding the initial odometer and keeping overrides."""
        meter = self.meter
        self.entry.data = {**_DATA, "finalized": True}
        await meter._store.async_save(
            {
                "readings": [
                    {"timestamp": _START.isoformat(), "value": 1000, "initial": True},
                    {"timestamp": (_START + _HOUR).isoformat(), "value": 1100, "liters": 10},
                    {"timestamp": (_START + 37 * _HOUR).isoformat(), "value": 1300, "liters": 20},
                    {
                        "timestamp": (_START + 40 * _HOUR).isoformat(),
                        "value": 1400,
                        "liters": 10,
                        "days_since_last_refueling": 2.25,
                    },
                ]
            }
        )
        with patch.object(meter._store, "async_save", wraps=meter._store.async_save) as save:
            await meter.async_load()
            await meter.async_load()
            save.assert_awaited_once()
        stored = (await meter._store.async_load())["readings"]
        self.assertNotIn("days_since_last_refueling", stored[0])
        self.assertEqual(
            [row["days_since_last_refueling"] for row in stored[1:]], [None, 1.5, 2.25]
        )
        self.assertEqual(
            [row.average_days_since_last_refueling for row in meter.readings],
            [None, None, 1.5, 1.875],
        )
        self.assertTrue(meter.finalized)

    async def test_refueling_days_follow_edits(self) -> None:
        """Recalculate automatic intervals after timeline changes and preserve manual zero."""
        meter = self.meter
        fields = {"liters": 10, "trip_distance": 100}
        await meter.async_add_reading(None, _START, fields=fields)
        end = _START + 48 * _HOUR
        await meter.async_add_reading(None, end, fields={**fields, "full_tank": False})
        await meter.async_add_reading(
            None, end + _HOUR, fields={**fields, "days_since_last_refueling": 0}
        )
        await meter.async_add_reading(None, _START + 12 * _HOUR, fields=fields)
        self.assertEqual(
            [r.days_since_last_refueling for r in meter.readings], [None, 0.5, 1.5, 0]
        )
        self.assertEqual(meter.readings[2].average_days_since_last_refueling, 1)
        self.assertAlmostEqual(meter.latest_reading.average_days_since_last_refueling, 2 / 3)
        restored = FuelMeter(self.hass, self.entry, "Car")
        await restored.async_load()
        await restored.async_delete_reading(_START + 12 * _HOUR)
        self.assertEqual(restored.readings[1].days_since_last_refueling, 2)
        self.assertEqual(restored.latest_reading.days_since_last_refueling, 0)
        await restored.async_update_reading(
            end + _HOUR, None, end + 6 * _HOUR, fields={**fields, "days_since_last_refueling": ""}
        )
        self.assertEqual(restored.latest_reading.days_since_last_refueling, 0.25)
        self.assertEqual(restored.latest_reading.average_days_since_last_refueling, 1.125)

    async def test_receipt_edits_and_reload(self) -> None:
        """Restore a legacy first purchase and recalculate later automatic distances."""
        meter = self.meter
        await meter._store.async_save(
            {"readings": [{"timestamp": _START.isoformat(), "value": 1000, **_RECEIPT}]}
        )
        await meter.async_load()
        first = meter.latest_reading
        self.assertTrue(first.full_tank)
        self.assertIsNone(first.distance)
        self.assertIsNone(first.consumption)
        self.assertIsNone(first.cost_per_100km)
        self.assertIsNone(first.average_consumption)
        self.assertEqual(first.total_distance, 0)
        self.assertEqual(first.total_liters, 40)
        self.assertEqual(first.total_amount, 68.40)
        self.assertAlmostEqual(first.price_per_liter, 1.71)
        self.assertAlmostEqual(first.average_price_per_liter, 1.71)
        self.assertIsNone(first.average_cost_per_100km)
        second = await meter.async_add_reading(
            1500, _START + 2 * _HOUR, fields=_RECEIPT
        )
        self.assertEqual(second.distance, 500)
        self.assertEqual(second.consumption, 8)
        self.assertAlmostEqual(second.cost_per_100km, 13.68)
        self.assertEqual(second.average_consumption, 8)
        self.assertEqual(second.total_liters, 80)
        self.assertEqual(second.average_cost_per_100km, 13.68)
        manual = {**_RECEIPT, "trip_distance": 250}
        await meter.async_add_reading(1300, _START + _HOUR, fields=manual)
        self.assertEqual(meter.latest_reading.distance, 200)
        self.assertEqual(meter.latest_reading.consumption, 20)
        self.assertAlmostEqual(meter.latest_reading.cost_per_100km, 34.2)
        self.assertEqual(meter.latest_reading.total_distance, 450)
        self.assertEqual(meter.latest_reading.total_amount, 205.20)
        self.assertAlmostEqual(meter.latest_reading.average_consumption, 8000 / 450)
        await meter.async_update_reading(
            _START, 1100, _START, fields={**_RECEIPT, "trip_distance": 0}
        )
        self.assertEqual(meter.readings[1].distance, 250)
        self.assertEqual(meter.readings[1].consumption, 16)
        restored = FuelMeter(self.hass, self.entry, "Car")
        await restored.async_load()
        self.assertEqual(restored.readings, meter.readings)
        latest, middle, _ = _meter_payload(restored)["readings"]
        self.assertIsNone(latest["trip_distance"])
        self.assertEqual(middle["trip_distance"], 250)
        self.assertEqual(latest["total_liters"], 120)
        self.assertEqual(latest["total_distance"], 450)
        self.assertAlmostEqual(latest["cost_per_100km"], 34.2)
        self.assertAlmostEqual(latest["average_consumption"], 8000 / 450)
        self.assertAlmostEqual(latest["average_price_per_liter"], 1.71)
        self.assertAlmostEqual(latest["average_cost_per_100km"], 13680 / 450)
        await restored.async_delete_reading(_START + _HOUR)
        self.assertEqual(restored.latest_reading.distance, 400)
        self.assertAlmostEqual(restored.latest_reading.cost_per_100km, 17.1)
        self.assertEqual(restored.latest_reading.average_consumption, 10)
        await restored.async_delete_reading(_START)
        self.assertIsNone(restored.latest_reading.consumption)
        self.assertIsNone(restored.latest_reading.average_consumption)
        self.assertIsNone(restored.latest_reading.average_cost_per_100km)

    async def test_vehicle_csv_download_and_reimport(self) -> None:
        """Export a finalized vehicle and preserve saved seconds after reopening it."""
        self.hass.config_entries = Mock()
        self.hass.config_entries.async_get_entry.return_value = SimpleNamespace(
            domain=DOMAIN, state=ConfigEntryState.LOADED, runtime_data=self.meter
        )
        for index in range(12):
            await self.meter.async_add_reading(
                1000 + index * 100,
                _START + timedelta(days=index, hours=18, minutes=47, seconds=23),
                fields={**_RECEIPT, "trip_distance": 100, "full_tank": True},
            )
        self.entry.data = {**_DATA, "finalized": True}
        payload = _meter_payload(self.meter)
        self.assertIs(payload["finalized"], True)
        self.assertEqual(payload["available_units"], ("km",))
        self.assertLess(len(payload["readings"]), 12)
        connection = Mock()
        connection.user.is_admin = True
        websocket_export_readings(
            self.hass,
            connection,
            {
                "type": f"{DOMAIN}/readings/export",
                "id": 1,
                "config_entry_id": "car",
                "unit": "km",
            },
        )
        await self.hass.async_block_till_done(wait_background_tasks=True)
        connection.send_result.assert_called_once()
        exported = connection.send_result.call_args.args[1]
        self.assertEqual(exported["filename"], "manual-energy-metering-car.csv")
        rows = parse_fuel_csv(exported["content"], existing=True)
        self.assertEqual(len(rows), 12)
        before = self.meter.readings
        for saved, exported_row in zip(before, rows, strict=True):
            self.assertEqual(exported_row.timestamp, saved.timestamp.replace(second=0))
            self.assertEqual(exported_row.fuel_type, saved.fuel_type)
        items = [row.as_dict(derived=False) for row in rows]
        with self.assertRaises(ReadingError) as raised:
            await self.meter.async_import_readings(items)
        self.assertEqual(raised.exception.translation_key, "meter_finalized")
        self.assertEqual(self.meter.readings, before)
        self.entry.data = {**_DATA, "finalized": False}
        self.assertEqual(
            await self.meter.async_import_readings(items),
            {"added": 0, "updated": 0, "unchanged": 12},
        )
        self.assertEqual(self.meter.readings, before)

    async def test_initial_odometer_edit(self) -> None:
        """Correct a CSV starting point through the panel command without creating a purchase."""
        await self.meter.async_import_readings(
            [
                {
                    "timestamp": _START.isoformat(),
                    "value": 1000,
                    "initial": True,
                    "fuel_type": "Super",
                },
                {
                    "timestamp": (_START + 2 * _HOUR).isoformat(),
                    "value": 1500,
                    **_RECEIPT,
                },
            ]
        )
        self.hass.config_entries = Mock()
        self.hass.config_entries.async_get_entry.return_value = SimpleNamespace(
            domain=DOMAIN,
            state=ConfigEntryState.LOADED,
            runtime_data=self.meter,
            disabled_by=None,
        )
        self.hass.config_entries.async_loaded_entries.return_value = [
            self.hass.config_entries.async_get_entry.return_value
        ]
        connection = Mock()
        connection.user.is_admin = True
        message = {
            "id": 1,
            "type": f"{DOMAIN}/readings/update",
            "config_entry_id": "car",
            "original_timestamp": _START.isoformat(),
            "timestamp": (_START + _HOUR).isoformat(),
            "value": 1100,
        }
        websocket_update_reading(self.hass, connection, message)
        await self.hass.async_block_till_done(wait_background_tasks=True)
        connection.send_result.assert_called_once()
        payload = connection.send_result.call_args.args[1]
        self.assertTrue(payload["readings"][-1]["initial"])
        self.assertEqual(payload["comparison_history_urls"], {})
        restored = FuelMeter(self.hass, self.entry, "Car")
        await restored.async_load()
        start, receipt = restored.readings
        self.assertEqual(start.timestamp, _START + _HOUR)
        self.assertEqual(start.value, 1100)
        self.assertEqual(start.fuel_type, "Super")
        self.assertIsNone(start.liters)
        self.assertIsNone(start.amount)
        self.assertEqual(receipt.distance, 400)
        self.assertEqual(receipt.total_liters, 40)
        self.assertEqual(receipt.total_amount, 68.40)
        with self.assertRaises(ReadingError):
            await restored.async_update_reading(
                receipt.timestamp, 1500, receipt.timestamp
            )
        self.assertEqual(restored.readings, (start, receipt))

    async def test_refueling_action(self) -> None:
        """Submit and correct receipts, then check that finalization blocks actions."""
        self.hass.http = Mock()
        self.hass.config_entries = Mock()
        self.hass.config_entries.async_get_entry.return_value = SimpleNamespace(
            domain=DOMAIN, state=ConfigEntryState.LOADED, runtime_data=self.meter
        )
        with (
            patch.object(integration, "async_register_readings_panel"),
            patch.object(integration, "async_register_websocket_commands"),
        ):
            await integration.async_setup(self.hass, {})
        data = {
            "config_entry_id": "car",
            "timestamp": _START.isoformat(),
            "odometer": 1000,
            "trip_distance": 500,
            **_RECEIPT,
        }
        await self.hass.services.async_call(
            DOMAIN, "add_refueling", data, blocking=True
        )
        self.assertEqual(self.meter.latest_reading.consumption, 8)
        await self.hass.services.async_call(
            DOMAIN, "add_refueling", {**data, "amount": 70}, blocking=True
        )
        self.assertEqual(len(self.meter.readings), 1)
        self.assertEqual(self.meter.latest_reading.price_per_liter, 1.75)
        self.assertAlmostEqual(self.meter.latest_reading.cost_per_100km, 14)
        await self.hass.services.async_call(
            DOMAIN,
            "add_refueling",
            {
                "config_entry_id": "car",
                "timestamp": (_START + _HOUR).isoformat(),
                "trip_distance": 200,
                "liters": 10,
                "days_since_last_refueling": 1.25,
            },
            blocking=True,
        )
        self.assertEqual(self.meter.latest_reading.consumption, 5)
        self.assertEqual(self.meter.latest_reading.days_since_last_refueling, 1.25)
        self.assertTrue(self.meter.latest_reading.full_tank)
        self.assertIsNone(self.meter.latest_reading.value)
        self.assertIsNone(self.meter.latest_reading.amount)
        await self.hass.services.async_call(
            DOMAIN,
            "add_refueling",
            {**data, "timestamp": (_START + 2 * _HOUR).isoformat(), "full_tank": False},
            blocking=True,
        )
        self.assertFalse(self.meter.latest_reading.full_tank)
        self.assertIsNone(self.meter.latest_reading.consumption)
        before = self.meter.readings
        self.entry.data = {**_DATA, "finalized": True}
        for service, values in (
            ("add_refueling", {**data, "amount": 30}),
            ("delete_reading", {"config_entry_id": "car", "timestamp": data["timestamp"]}),
        ):
            with self.assertRaises(ServiceValidationError) as raised:
                await self.hass.services.async_call(DOMAIN, service, values, blocking=True)
            self.assertEqual(raised.exception.translation_key, "meter_finalized")
        self.assertEqual(self.meter.readings, before)

    async def test_finalized_vehicle_blocks_writes(self) -> None:
        """Reject direct writes and CSV enrichment until the vehicle is reopened."""
        fields = {"liters": 20, "trip_distance": 250}
        await self.meter.async_add_reading(1000, _START, fields=fields)
        before = self.meter.readings
        self.entry.data = {**_DATA, "finalized": True}
        for operation in (
            self.meter.async_add_reading(1250, _START + _HOUR, fields=fields),
            self.meter.async_update_reading(
                _START, 1000, _START, fields={**fields, "amount": 30}
            ),
            self.meter.async_import_readings(
                [{"timestamp": _START, "value": 1000, **fields, "amount": 30}]
            ),
        ):
            with self.assertRaises(ReadingError) as raised:
                await operation
            self.assertEqual(raised.exception.translation_key, "meter_finalized")
        self.assertEqual(self.meter.readings, before)
        self.entry.data = {**_DATA, "finalized": False}
        await self.meter.async_delete_reading(_START)
        self.assertEqual(self.meter.readings, ())

    async def test_interpolation(self) -> None:
        """Interpolate independently across rising and falling values and hold fuel types."""
        await self.meter.async_add_reading(
            1000, _START, fields={**_RECEIPT, "trip_distance": 400}
        )
        end = _START + 2 * _HOUR
        await self.meter.async_add_reading(
            1500, end, fields={"liters": 30, "amount": 45, "fuel_type": "Super E10"}
        )
        for field, expected in {
            "value": 1250,
            "distance": 450,
            "liters": 35,
            "amount": 56.70,
            "consumption": 8,
            "price_per_liter": 1.605,
            "cost_per_100km": 13.05,
            "total_liters": 55,
            "total_amount": 90.90,
            "total_distance": 650,
            "average_consumption": (10 + 7000 / 900) / 2,
            "average_price_per_liter": (1.71 + 1.62) / 2,
            "average_cost_per_100km": (17.1 + 12.6) / 2,
        }.items():
            self.assertAlmostEqual(self.meter.value_at(field, _START + _HOUR), expected)
        self.assertEqual(self.meter.value_at("fuel_type", _START + _HOUR), "Super E5")
        self.assertEqual(self.meter.value_at("fuel_type", end), "Super E10")
        self.assertIsNone(self.meter.value_at("value", _START - _HOUR))
        self.assertEqual(self.meter.value_at("liters", end + _HOUR), 30)

    async def test_invalid_inputs_are_atomic(self) -> None:
        """Reject invalid receipts and collisions without modifying saved data."""
        with self.assertRaises(ReadingError):
            await self.meter.async_add_reading(1000, _START, fields=_RECEIPT)
        first = await self.meter.async_add_reading(
            1000, _START, fields={**_RECEIPT, "trip_distance": 0}
        )
        end = _START + _HOUR
        for value in (
            {"liters": 0},
            {"liters": float("inf")},
            {"amount": 19.999},
            {"amount": -1},
            {"trip_distance": -1},
            {"days_since_last_refueling": -1},
            {"days_since_last_refueling": float("nan")},
            {"days_since_last_refueling": float("inf")},
            {"days_since_last_refueling": True},
            {"fuel_type": " "},
            {"full_tank": "false"},
            {},
        ):
            with self.subTest(value=value), self.assertRaises(ReadingError):
                fields = {**_RECEIPT, **value} if value else {}
                await self.meter.async_add_reading(1100, end, fields=fields)
        with self.assertRaises(ReadingError):
            await self.meter.async_add_reading(900, end, fields=_RECEIPT)
        self.assertEqual(self.meter.readings, (first,))
        second = await self.meter.async_add_reading(1000, end, fields=_RECEIPT)
        self.assertIsNone(second.consumption)
        with self.assertRaises(ReadingError):
            await self.meter.async_update_reading(_START, 1000, end, fields=_RECEIPT)
        self.assertEqual(self.meter.readings, (first, second))

    async def test_zero_distance_clears_previous_consumption(self) -> None:
        """A refueling at the same odometer reading has no calculable consumption."""
        await self.meter.async_add_reading(
            1000, _START, fields={**_RECEIPT, "trip_distance": 500}
        )
        await self.meter.async_add_reading(
            1000, _START + _HOUR, fields={**_RECEIPT, "amount": 60}
        )
        self.assertEqual(self.meter.value_at("distance", _START + _HOUR), 0)
        self.assertIsNone(self.meter.value_at("consumption", _START + _HOUR))
        self.assertIsNone(self.meter.value_at("cost_per_100km", _START + _HOUR))
        self.assertEqual(self.meter.latest_reading.total_liters, 80)
        self.assertEqual(self.meter.latest_reading.total_distance, 500)
        self.assertEqual(self.meter.latest_reading.average_consumption, 8)
        self.assertEqual(self.meter.latest_reading.average_price_per_liter, 1.605)
        self.assertEqual(self.meter.latest_reading.average_cost_per_100km, 13.68)

    async def test_partial_receipts(self) -> None:
        """Keep missing values as gaps and calculate averages using matching inputs."""
        meter = self.meter
        first = await meter.async_add_reading(
            None, _START, fields={"liters": 20, "trip_distance": 250}
        )
        self.assertEqual(first.consumption, 8)
        self.assertEqual(first.total_liters, 20)
        self.assertEqual(first.total_distance, 250)
        for field in (
            "value", "amount", "fuel_type", "price_per_liter", "cost_per_100km",
            "total_amount", "average_price_per_liter", "average_cost_per_100km",
        ):
            self.assertIsNone(getattr(first, field))
        with self.assertRaises(ReadingError):
            await meter.async_add_reading(1000, _START + _HOUR, fields={"liters": 20})
        await meter.async_add_reading(
            1000, _START + _HOUR, fields={"liters": 20, "trip_distance": 250, "amount": 30}
        )
        self.assertEqual(meter.latest_reading.average_price_per_liter, 1.5)
        self.assertEqual(meter.latest_reading.average_cost_per_100km, 12)
        last = await meter.async_add_reading(1400, _START + 2 * _HOUR, fields={"liters": 40})
        self.assertEqual(last.distance, 400)
        self.assertEqual(last.average_consumption, 8000 / 900)
        self.assertIsNone(last.average_price_per_liter)
        self.assertIsNone(last.total_amount)
        restored = FuelMeter(self.hass, self.entry, "Car")
        await restored.async_load()
        self.assertEqual(restored.readings, meter.readings)
        self.assertIsNone(_meter_payload(restored)["readings"][-1]["value"])

    async def test_rates_across_partial_refuelings(self) -> None:
        """Backfill both rates on closing a group and recalculate them after edits."""
        meter = self.meter
        await meter.async_add_reading(
            1000, _START, fields={"liters": 40, "trip_distance": 500, "amount": 75}
        )
        await meter.async_add_reading(
            1200,
            _START + _HOUR,
            fields={"liters": 10, "amount": 10, "full_tank": False},
        )
        await meter.async_add_reading(
            1300,
            _START + 2 * _HOUR,
            fields={"liters": 5, "amount": 0, "full_tank": False},
        )
        self.assertEqual([r.consumption for r in meter.readings], [8, None, None])
        self.assertEqual([r.cost_per_100km for r in meter.readings], [15, None, None])
        self.assertEqual(meter.latest_reading.average_consumption, 8)
        self.assertEqual(meter.latest_reading.average_cost_per_100km, 15)
        self.assertEqual(meter.latest_reading.price_per_liter, 0)
        self.assertEqual(meter.latest_reading.total_amount, 85)
        self.assertEqual(meter.latest_reading.total_liters, 55)
        self.assertEqual(meter.latest_reading.total_distance, 800)
        self.assertIsNone(meter.value_at("consumption", _START + _HOUR))
        self.assertIsNone(meter.value_at("cost_per_100km", _START + _HOUR))
        end = _START + 3 * _HOUR
        await meter.async_add_reading(1500, end, fields={"liters": 15, "amount": 30})
        self.assertEqual([r.consumption for r in meter.readings], [8, 6, 6, 6])
        self.assertEqual([r.cost_per_100km for r in meter.readings], [15, 8, 8, 8])
        self.assertEqual(meter.latest_reading.average_consumption, 7)
        self.assertEqual(meter.latest_reading.average_cost_per_100km, 11.5)
        self.assertEqual(meter.latest_reading.price_per_liter, 2)
        self.assertEqual(meter.value_at("consumption", _START + _HOUR), 6)
        self.assertEqual(meter.value_at("cost_per_100km", _START + _HOUR), 8)
        restored = FuelMeter(self.hass, self.entry, "Car")
        await restored.async_load()
        self.assertEqual(restored.readings, meter.readings)
        self.assertEqual(
            [r["full_tank"] for r in _meter_payload(restored)["readings"]],
            [True, False, False, True],
        )
        await restored.async_update_reading(
            _START + _HOUR,
            1200,
            _START + _HOUR,
            fields={"liters": 10, "amount": 10, "full_tank": True},
        )
        self.assertEqual(
            [r.consumption for r in restored.readings], [8, 5, 2000 / 300, 2000 / 300]
        )
        self.assertEqual([r.cost_per_100km for r in restored.readings], [15, 5, 10, 10])
        await restored.async_delete_reading(end)
        self.assertEqual([r.consumption for r in restored.readings], [8, 5, None])
        self.assertEqual([r.cost_per_100km for r in restored.readings], [15, 5, None])

    async def test_missing_amount_in_refueling_group(self) -> None:
        """Exclude an incomplete cost interval until a later CSV provides its missing amount."""
        meter = self.meter
        await meter.async_add_reading(
            1000,
            _START,
            fields={"liters": 10, "trip_distance": 200, "full_tank": False},
        )
        await meter.async_add_reading(
            1300, _START + _HOUR, fields={"liters": 30, "amount": 45}
        )
        self.assertEqual([r.consumption for r in meter.readings], [8, 8])
        self.assertEqual([r.cost_per_100km for r in meter.readings], [None, None])
        self.assertIsNone(meter.latest_reading.average_cost_per_100km)
        self.assertEqual(meter.latest_reading.price_per_liter, 1.5)
        await meter.async_add_reading(
            1500, _START + 2 * _HOUR, fields={"liters": 20, "amount": 30}
        )
        self.assertEqual(meter.latest_reading.average_cost_per_100km, 15)
        rows = parse_fuel_csv(
            "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Tankart\n"
            "01.01.2026;1000;200;10;10;2\n"
        )
        await meter.async_import_readings([rows[0].as_dict(derived=False)])
        self.assertEqual([r.cost_per_100km for r in meter.readings], [11, 11, 15])
        self.assertAlmostEqual(meter.latest_reading.average_cost_per_100km, 8500 / 700)

    async def test_reimport_fills_missing_tank_status(self) -> None:
        """Backfill a legacy flag once and preserve an explicit correction on later imports."""
        meter = self.meter
        await meter._store.async_save(
            {
                "readings": [
                    {"timestamp": _START.isoformat(), "value": 1000, "liters": 10, "trip_distance": 200},
                    {"timestamp": (_START + _HOUR).isoformat(), "value": 1300, "liters": 30, "full_tank": True},
                ]
            }
        )
        await meter.async_load()
        self.assertEqual([r.consumption for r in meter.readings], [5, 10])
        rows = parse_fuel_csv(
            "Datum;Km-Stand;Teil-Km;Spritmenge;Tankart\n"
            "01.01.2026;1000;200;10;2\n"
            "01.01.2026;1300;;30;1\n"
        )
        items = [row.as_dict(derived=False) for row in rows]
        self.assertEqual(
            await meter.async_import_readings(items),
            {"added": 0, "updated": 1, "unchanged": 1},
        )
        self.assertEqual([r.consumption for r in meter.readings], [8, 8])
        self.assertEqual(
            await meter.async_import_readings(items),
            {"added": 0, "updated": 0, "unchanged": 2},
        )
        await meter.async_update_reading(
            _START, 1000, _START, fields={"liters": 10, "trip_distance": 200, "full_tank": True}
        )
        await meter.async_import_readings(items)
        self.assertEqual([r.consumption for r in meter.readings], [5, 10])

    async def test_reimport_adds_explicit_day_intervals_once(self) -> None:
        """Fill an automatic value, protect a manual one and derive gaps from stored times."""
        meter = self.meter
        fields = {"liters": 10, "trip_distance": 100}
        await meter.async_add_reading(1000, _START, fields=fields)
        await meter.async_add_reading(1100, _START + 36 * _HOUR, fields=fields)
        await meter.async_add_reading(
            1200, _START + 48 * _HOUR, fields={**fields, "days_since_last_refueling": 4}
        )
        content = (
            "Datum;Km-Stand;Teil-Km;Spritmenge;Bemerkung\n"
            "02.01.2026;1100;100;10;2,50 Tage seit dem letzten Tankvorgang\n"
            "03.01.2026;1200;100;10;3 Tage seit dem letzten Tankvorgang\n"
            "04.01.2026;1300;100;10;12:00 Uhr\n"
        )
        with patch("homeassistant.util.dt.DEFAULT_TIME_ZONE", new=UTC):
            rows = parse_fuel_csv(content, existing=True)
            items = [row.as_dict(derived=False) for row in rows]
            self.assertEqual(
                await meter.async_import_readings(items),
                {"added": 1, "updated": 1, "unchanged": 1},
            )
            self.assertEqual(
                await meter.async_import_readings(items),
                {"added": 0, "updated": 0, "unchanged": 3},
            )
        self.assertEqual(
            [row.days_since_last_refueling for row in meter.readings], [None, 2.5, 4, 1.5]
        )
        self.assertAlmostEqual(meter.latest_reading.average_days_since_last_refueling, 8 / 3)
        restored = FuelMeter(self.hass, self.entry, "Car")
        await restored.async_load()
        self.assertEqual(restored.readings, meter.readings)

    async def test_reimport_completes_receipts(self) -> None:
        """Match local dates across different times and persist only missing fields."""
        meter = self.meter
        await meter.async_add_reading(
            None, _START, fields={"liters": 20, "trip_distance": 250, "amount": 0}
        )
        await meter.async_add_reading(
            1500, _START + _HOUR, fields={"liters": 30, "trip_distance": 500, "fuel_type": "E5"}
        )
        csv = (
            "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Kraftstoff\n"
            "01.01.2026;1000;250;20;30;7\n"
            "01.01.2026;1500;450;30;45;20\n"
            "02.01.2026;1800;;20;30;7\n"
        )
        rows = [item.as_dict(derived=False) for item in parse_fuel_csv(csv)]
        counts = await meter.async_import_readings(rows)
        self.assertEqual(counts, {"added": 1, "updated": 2, "unchanged": 0})
        first, second, last = meter.readings
        self.assertEqual((first.timestamp, first.value, first.amount), (_START, 1000, 0))
        self.assertEqual(first.fuel_type, "Super")
        self.assertEqual((second.timestamp, second.distance), (_START + _HOUR, 500))
        self.assertEqual(second.fuel_type, "E5")
        self.assertEqual(second.price_per_liter, 1.5)
        self.assertEqual(last.total_amount, 75)
        self.assertEqual(last.total_distance, 1050)
        with patch.object(meter._store, "async_save") as save:
            counts = await meter.async_import_readings(rows)
            self.assertEqual(counts, {"added": 0, "updated": 0, "unchanged": 3})
            save.assert_not_called()
        with self.assertRaises(ValueError):
            await meter.async_import_readings([{**rows[2], "value": 900}])
        self.assertEqual(meter.readings, (first, second, last))

    async def test_import_keeps_distinct_same_day_purchases(self) -> None:
        """Match each row only once against the history that existed before this upload."""
        content = (
            "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten\n"
            "01.01.2026;1000;100;10;20\n"
            "01.01.2026;1000;0;10;18\n"
        )
        items = [row.as_dict(derived=False) for row in parse_fuel_csv(content)]
        self.assertEqual(
            await self.meter.async_import_readings(items),
            {"added": 2, "updated": 0, "unchanged": 0},
        )
        self.assertEqual([row.amount for row in self.meter.readings], [20, 18])
        self.assertEqual(self.meter.latest_reading.total_liters, 20)
        self.assertEqual(self.meter.latest_reading.total_amount, 38)
        self.assertEqual(
            await self.meter.async_import_readings(items),
            {"added": 0, "updated": 0, "unchanged": 2},
        )

    async def test_import_needs_matching_mileage(self) -> None:
        """Compare an odometer-only row with the saved trip using the preceding mileage."""
        meter = self.meter
        await meter.async_add_reading(1000, _START, fields={**_RECEIPT, "trip_distance": 500})
        await meter.async_add_reading(
            None, _START + _HOUR, fields={"trip_distance": 100, "liters": 10}
        )
        before = meter.readings
        content = "Datum;Km-Stand;Spritmenge;Kosten\n01.01.2026;1300;10;18\n"
        items = [row.as_dict(derived=False) for row in parse_fuel_csv(content, existing=True)]
        with self.assertRaises(ReadingError) as caught:
            await meter.async_import_readings(items)
        self.assertEqual(caught.exception.translation_key, "fuel_csv_ambiguous")
        self.assertEqual(meter.readings, before)
        self.assertEqual(
            await meter.async_import_readings([{**items[0], "value": 1100}]),
            {"added": 0, "updated": 1, "unchanged": 0},
        )
        self.assertEqual(meter.latest_reading.value, 1100)
        self.assertEqual(meter.latest_reading.amount, 18)

    async def test_import_rejects_ambiguous_mileage(self) -> None:
        """A matching date and volume alone cannot identify a purchase."""
        await self.meter.async_add_reading(
            None, _START, fields={"trip_distance": 100, "liters": 10}
        )
        with self.assertRaises(ReadingError) as caught:
            await self.meter.async_import_readings([
                {"timestamp": _START + _HOUR, "value": 1000, "liters": 10, "amount": 18}
            ])
        self.assertEqual(caught.exception.translation_key, "fuel_csv_ambiguous")
        self.assertIsNone(self.meter.latest_reading.amount)

    async def test_import_uses_enriched_odometer_for_placement(self) -> None:
        """Place a later purchase after a matched afternoon stop with a newly known odometer."""
        afternoon = _START + 13 * _HOUR
        await self.meter.async_add_reading(
            None, afternoon, fields={"trip_distance": 100, "liters": 10}
        )
        content = (
            "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten\n"
            "01.01.2026;1000;100;10;20\n"
            "01.01.2026;1200;;20;30\n"
        )
        items = [row.as_dict(derived=False) for row in parse_fuel_csv(content)]
        self.assertEqual(
            await self.meter.async_import_readings(items),
            {"added": 1, "updated": 1, "unchanged": 0},
        )
        first, second = self.meter.readings
        self.assertEqual((first.timestamp, first.value), (afternoon, 1000))
        self.assertGreater(second.timestamp, afternoon)
        self.assertEqual(second.distance, 200)
        self.assertEqual(
            second.days_since_last_refueling, (second.timestamp - afternoon) / timedelta(days=1)
        )

    async def test_history_limit_applies_to_combined_timeline(self) -> None:
        """Reject an oversized merge and manual edits before writing or notifying sensors."""
        meter = self.meter
        await meter.async_add_reading(1000, _START, fields={**_RECEIPT, "trip_distance": 100})
        last_hour = _START.replace(year=_START.year + MAX_FUEL_HISTORY_YEARS)
        await meter.async_add_reading(1100, last_hour, fields=_RECEIPT)
        before = meter.readings
        listener = Mock()
        meter.async_add_listener(listener)
        with patch.object(meter._store, "async_save") as save:
            with self.assertRaises(ReadingError) as caught:
                await meter.async_import_readings([
                    {"timestamp": last_hour + _HOUR, "value": 1200, **_RECEIPT}
                ])
            self.assertEqual(caught.exception.translation_key, "fuel_history_too_long")
            with self.assertRaises(ReadingError):
                await meter.async_add_reading(1200, last_hour + _HOUR, fields=_RECEIPT)
            save.assert_not_called()
        listener.assert_not_called()
        self.assertEqual(meter.readings, before)

    async def test_long_vehicle_history(self) -> None:
        """Import several decades and stream the affected hours without duplicates."""
        rows = parse_fuel_csv(
            "Datum;Km-Stand;Teil-Km;Spritmenge\n"
            "01.01.1990;1000;100;10\n"
            "01.01.2026;1500;500;40\n"
        )
        await self.meter.async_import_readings([row.as_dict(derived=False) for row in rows])
        points = self.meter.series("value")
        hours = _changed_hours((), points)
        self.assertEqual(next(hours), points[0].timestamp)
        self.assertEqual(next(hours), points[0].timestamp + _HOUR)
        self.assertEqual(next(hours), points[0].timestamp + 2 * _HOUR)

    async def test_same_day_import(self) -> None:
        """Insert an earlier stop without shifting a matched local timestamp."""
        meter = self.meter
        evening = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)
        await meter.async_add_reading(
            1500, evening, fields={"liters": 30, "trip_distance": 500}
        )
        with patch(
            "homeassistant.util.dt.DEFAULT_TIME_ZONE",
            new=ZoneInfo("Europe/Berlin"),
        ):
            content = (
                "Datum;Km-Stand;Teil-Km;Spritmenge;Kosten\n"
                "02.01.2026;1000;250;20;30\n"
                "02.01.2026;1500;500;30;45\n"
            )
            rows = [item.as_dict(derived=False) for item in parse_fuel_csv(content)]
            await meter.async_import_readings(rows)
            first, last = meter.readings
            self.assertEqual(first.timestamp, evening - timedelta(minutes=1))
            self.assertEqual(last.timestamp, evening)
            self.assertEqual(last.amount, 45)
            self.assertEqual(last.total_amount, 75)
            self.assertEqual(
                await meter.async_import_readings(rows),
                {"added": 0, "updated": 0, "unchanged": 2},
            )
            extra = parse_fuel_csv(
                "Datum;Km-Stand;Spritmenge\n03.01.2026;1800;20\n",
                existing=True,
            )
            await meter.async_import_readings([extra[0].as_dict(derived=False)])
            self.assertEqual(meter.latest_reading.distance, 300)
            self.assertIsNone(meter.latest_reading.amount)

    async def test_history_links_include_isolated_final_measurements(self) -> None:
        """Extend only the links whose final point starts a new hourly measurement."""
        meter = self.meter
        meter.entity_ids.update(
            value="sensor.odometer", consumption="sensor.consumption",
            amount="sensor.amount", fuel_type="sensor.fuel_type",
        )
        end = _START + 12 * _HOUR
        await meter.async_import_readings([
            {"timestamp": _START, "value": 1000, "initial": True},
            {"timestamp": end, "value": 1500, **_RECEIPT},
        ])
        links = _meter_payload(meter)["history_urls"]
        for field in ("consumption", "amount", "fuel_type", "value"):
            query = parse_qs(urlsplit(links[field]).query)
            expected = end if field == "value" else end + _HOUR
            self.assertEqual(datetime.fromisoformat(query["end_date"][0]), expected)
        self.assertEqual(_hourly_value(meter.series("consumption"), end)["mean"], 8)
        self.assertIsNone(_hourly_value(meter.series("value"), end))

    async def test_vehicle_comparison_history(self) -> None:
        """Compare all 16 sensors and open the available averages in a single graph."""
        without_price_or_type = {
            "value",
            "distance",
            "days_since_last_refueling",
            "liters",
            "consumption",
            "total_liters",
            "total_distance",
            "average_consumption",
            "average_days_since_last_refueling",
        }
        fields = without_price_or_type | {
            "amount",
            "fuel_type",
            "price_per_liter",
            "cost_per_100km",
            "total_amount",
            "average_price_per_liter",
            "average_cost_per_100km",
        }
        entries = []
        end = _START + 12 * _HOUR
        for name, start, receipt in (
            ("car", _START + _HOUR, {**_RECEIPT, "amount": 0}),
            ("van", _START, _RECEIPT),
            ("bike", _START + 2 * _HOUR, {"liters": 10}),
            ("initial", _START + 3 * _HOUR, None),
            ("disabled", _START - _HOUR, _RECEIPT),
        ):
            entry = SimpleNamespace(
                data={**_DATA, "meter_id": name},
                domain=DOMAIN,
                state=ConfigEntryState.LOADED,
                disabled_by="user" if name == "disabled" else None,
            )
            meter = entry.runtime_data = FuelMeter(self.hass, entry, name)
            meter.entity_ids.update(
                {key: f"sensor.{name}_{key}" for key in fields}
            )
            readings = [{"timestamp": start, "value": 1000, "initial": True}]
            if receipt is not None:
                readings.append(
                    {"timestamp": end, "value": 1500, "days_since_last_refueling": 1.5, **receipt}
                )
            await meter.async_import_readings(readings)
            entries.append(entry)
        entries.append(SimpleNamespace(disabled_by=None, runtime_data=object()))
        self.hass.config_entries = Mock()
        self.hass.config_entries.async_get_entry.return_value = entries[0]
        self.hass.config_entries.async_loaded_entries.return_value = entries
        connection = Mock()
        connection.user.is_admin = True
        message = {"id": 1, "type": f"{DOMAIN}/readings/list", "config_entry_id": "car"}
        with patch.object(entity_registry, "async_get") as registry:
            registry.return_value.async_get.return_value = None
            websocket_list_readings(self.hass, connection, message)
            payload = connection.send_result.call_args.args[1]
            links = payload["comparison_history_urls"]
            self.assertEqual(links.keys(), fields | {"all_averages"})
            averages = parse_qs(urlsplit(links["all_averages"]).query)
            self.assertEqual(averages["start_date"], [_START.isoformat()])
            self.assertEqual(averages["end_date"], [(end + _HOUR).isoformat()])
            self.assertCountEqual(
                averages["entity_id"][0].split(","),
                [
                    f"sensor.{name}_{field}"
                    for field in fields
                    if field.startswith("average_")
                    for name in ("car", "van", "bike")
                    if name != "bike" or field in without_price_or_type
                ],
            )
            for field in fields:
                url = links[field]
                query = parse_qs(urlsplit(url).query)
                expected = [f"sensor.car_{field}", f"sensor.van_{field}"]
                if field in without_price_or_type:
                    expected.append(f"sensor.bike_{field}")
                if field == "value":
                    expected.append("sensor.initial_value")
                self.assertEqual(query["entity_id"][0].split(","), expected)
                self.assertEqual(query["start_date"], [_START.isoformat()])
                last = end if field == "value" or field.startswith("total_") else end + _HOUR
                self.assertEqual(query["end_date"], [last.isoformat()])
            single = urlsplit(payload["history_urls"]["consumption"])
            self.assertEqual(
                parse_qs(single.query)["entity_id"], ["sensor.car_consumption"]
            )
            registry.return_value.async_get.side_effect = {
                "sensor.van_cost_per_100km": SimpleNamespace(disabled=True),
                "sensor.van_fuel_type": SimpleNamespace(disabled=True),
                "sensor.van_average_days_since_last_refueling": SimpleNamespace(disabled=True),
            }.get
            websocket_list_readings(self.hass, connection, message)
            links = connection.send_result.call_args.args[1]["comparison_history_urls"]
            self.assertEqual(links.keys(), fields - {"cost_per_100km", "fuel_type"} | {"all_averages"})
            self.assertNotIn("sensor.van_average_days_since_last_refueling", links["all_averages"])

    def test_fleet_days_use_each_vehicles_previous_purchase(self) -> None:
        """Count each interval once, including simultaneous and partial refuelings."""
        fields = {"liters": 10, "trip_distance": 100}
        car = FuelMeter.parse_readings([
            {"timestamp": _START, **fields},
            {"timestamp": _START + 12 * _HOUR, **fields, "full_tank": False},
            {"timestamp": _START + 48 * _HOUR, **fields},
        ])
        van = FuelMeter.parse_readings([
            {"timestamp": _START + 6 * _HOUR, **fields},
            {"timestamp": _START + 48 * _HOUR, **fields, "days_since_last_refueling": 4},
        ])
        bike = FuelMeter.parse_readings([{"timestamp": _START + 48 * _HOUR, **fields}])
        fleet = _combined_history([car, van, bike])
        self.assertEqual([r.days_since_last_refueling for r in fleet], [None, None, 0.5, 4])
        self.assertEqual(
            [r.average_days_since_last_refueling for r in fleet], [None, None, 0.5, 2]
        )

    async def test_combined_history_closes_only_the_same_vehicle(self) -> None:
        """Interleaved purchases share totals but only their own full tank closes a group."""
        first = self.meter
        other_entry = SimpleNamespace(data={**_DATA, "meter_id": "van"})
        second = FuelMeter(self.hass, other_entry, "Van")
        await first.async_import_readings(
            [
                {"timestamp": _START, "value": 1000, "initial": True},
                {
                    "timestamp": _START + _HOUR,
                    "value": 1100,
                    "liters": 10,
                    "amount": 15,
                    "full_tank": False,
                },
            ]
        )
        await second.async_import_readings(
            [
                {"timestamp": _START, "value": 95000, "initial": True},
                {
                    "timestamp": _START + 2 * _HOUR,
                    "value": 95400,
                    "liters": 20,
                    "amount": 40,
                },
            ]
        )
        partial, full = FuelMeter.combined_readings([first.readings, second.readings])
        self.assertIsNone(partial.consumption)
        self.assertIsNone(partial.cost_per_100km)
        self.assertEqual(full.average_consumption, 5)
        self.assertEqual(full.average_cost_per_100km, 10)
        self.assertEqual(full.total_liters, 30)
        self.assertEqual(full.total_amount, 55)
        self.assertEqual(full.total_distance, 500)

        await first.async_add_reading(
            1300, _START + 3 * _HOUR, fields={"liters": 20, "amount": 30}
        )
        combined = FuelMeter.combined_readings([first.readings, second.readings])
        self.assertEqual(
            [row.timestamp for row in combined],
            [_START + index * _HOUR for index in (1, 2, 3)],
        )
        self.assertEqual([row.distance for row in combined], [100, 400, 200])
        self.assertEqual([row.consumption for row in combined], [10, 5, 10])
        self.assertEqual([row.cost_per_100km for row in combined], [15, 10, 15])
        self.assertEqual(combined[-1].average_consumption, 5000 / 700)
        self.assertEqual(combined[-1].average_cost_per_100km, 8500 / 700)
        self.assertEqual(combined[-1].average_price_per_liter, 1.7)
        self.assertEqual(combined[-1].total_distance, 700)
        self.assertEqual(first.latest_reading.total_liters, 30)
        self.assertEqual(second.latest_reading.total_liters, 20)

    def test_combined_history_keeps_simultaneous_purchases(self) -> None:
        """Keep same-time receipts and exclude only the unpriced interval from cost rates."""
        first = FuelMeter.parse_readings(
            [
                {
                    "timestamp": _START,
                    "liters": 10,
                    "trip_distance": 100,
                    "full_tank": False,
                },
                {
                    "timestamp": _START + _HOUR,
                    "liters": 10,
                    "trip_distance": 100,
                    "amount": 20,
                },
            ]
        )
        second = FuelMeter.parse_readings(
            [{"timestamp": _START, "liters": 10, "trip_distance": 200, "amount": 15}]
        )
        combined = FuelMeter.combined_readings([first, second])
        self.assertEqual([row.consumption for row in combined], [10, 5, 10])
        self.assertEqual([row.cost_per_100km for row in combined], [None, 7.5, None])
        self.assertEqual(combined[-1].average_cost_per_100km, 7.5)
        self.assertEqual(combined[-1].average_consumption, 7.5)
        self.assertEqual(combined[-1].total_amount, 35)
        self.assertEqual(combined[1].total_amount, 15)
        self.assertEqual(combined[1].average_price_per_liter, 1.5)
        self.assertEqual(FuelMeter.combined_readings([]), [])

    async def test_history_gaps(self) -> None:
        """Keep zero-distance stops as boundaries for both distance-dependent measurements."""
        await self.meter.async_add_reading(
            1000, _START, fields={**_RECEIPT, "trip_distance": 500}
        )
        await self.meter.async_add_reading(1000, _START + 2 * _HOUR, fields=_RECEIPT)
        await self.meter.async_add_reading(
            1500, _START + 4 * _HOUR, fields={**_RECEIPT, "liters": 30, "amount": 45}
        )
        for field, first, last in (("consumption", 8, 6), ("cost_per_100km", 13.68, 9)):
            points = self.meter.series(field)
            for hour in (0, 1):
                row = _hourly_value(points, _START + hour * _HOUR)
                self.assertAlmostEqual(row["mean"], first)
            for hour in (2, 3):
                self.assertIsNone(_hourly_value(points, _START + hour * _HOUR))
                self.assertIsNone(self.meter.value_at(field, _START + hour * _HOUR))
            self.assertEqual(_hourly_value(points, _START + 4 * _HOUR)["mean"], last)

    def test_multiple_stops_in_a_partial_hour(self) -> None:
        """Average each linear segment by its duration and include the interior peak."""
        points = (
            Reading(_START + timedelta(minutes=10), 10),
            Reading(_START + timedelta(minutes=20), 30),
            Reading(_START + timedelta(minutes=50), 20),
        )
        row = _hourly_value(points, _START)
        self.assertEqual(row["min"], 10)
        self.assertEqual(row["max"], 30)
        self.assertEqual(row["mean"], 23.75)
        self.assertIsNone(_hourly_value(points, _START + _HOUR))


class FuelRecorderTests(unittest.IsolatedAsyncioTestCase):
    """Verify the vehicle sensors and their histories against the SQLite recorder."""

    async def asyncSetUp(self) -> None:
        """Start a temporary Home Assistant instance with the SQLite recorder."""
        hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        self.addAsyncCleanup(hass.async_stop, force=True)
        await async_from_config_dict(
            {
                "recorder": {"auto_purge": False, "commit_interval": 0},
                "sensor": {},
                "http": {"server_port": 0, "server_host": "127.0.0.1"},
            },
            hass,
        )
        await hass.async_start()
        recorder = get_instance(hass)
        await asyncio.wait_for(recorder.async_recorder_ready.wait(), timeout=10)
        self.hass = hass
        self.recorder = recorder

    async def _setup_fleet(self, *names: str) -> list[ConfigEntry]:
        """Set up real vehicle platforms while substituting the HTTP and panel services."""
        hass = self.hass
        with (
            patch.object(integration, "async_register_readings_panel"),
            patch.object(integration, "async_register_websocket_commands"),
            patch.object(hass, "http", Mock()),
        ):
            await integration.async_setup(hass, {})
        hass.config.components.add(DOMAIN)
        entries = []
        for name in names:
            entry = ConfigEntry(
                data={**_DATA, "meter_id": name},
                discovery_keys=MappingProxyType({}),
                domain=DOMAIN,
                minor_version=1,
                options={},
                source="user",
                subentries_data=None,
                title=name,
                unique_id=name,
                version=6,
            )
            await hass.config_entries.async_add(entry)
            self.assertIs(entry.state, ConfigEntryState.LOADED)
            entries.append(entry)
        return entries

    async def test_fleet_sensors_follow_vehicle_changes(self) -> None:
        """Verify eight shared entities, their history and vehicle membership changes."""
        hass, recorder = self.hass, self.recorder
        entries = await self._setup_fleet("car", "van")
        car, van = (entry.runtime_data for entry in entries)
        await car.async_add_reading(
            1000, _START, fields={"liters": 10, "amount": 15, "trip_distance": 100}
        )
        await van.async_add_reading(
            500, _START, fields={"liters": 20, "amount": 40, "trip_distance": 400}
        )
        end = _START + 2 * _HOUR
        await hass.async_block_till_done()
        connection = Mock()
        connection.user.is_admin = True
        websocket_add_reading(
            hass,
            connection,
            {
                "id": 1,
                "type": f"{DOMAIN}/readings/add",
                "config_entry_id": entries[0].entry_id,
                "timestamp": end.isoformat(),
                "value": 1200,
                "liters": 20,
                "amount": 30,
            },
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        fleet = hass.data[DOMAIN][DATA_FLEET]
        ids = fleet.entity_ids.copy()
        expected = {
            "days_since_last_refueling": (2 / 24, "d"),
            "average_days_since_last_refueling": (2 / 24, "d"),
            "total_liters": (50, "L"),
            "total_amount": (85, "€"),
            "total_distance": (700, "km"),
            "average_consumption": (5000 / 700, "L/100 km"),
            "average_price_per_liter": (1.7, "€/L"),
            "average_cost_per_100km": (8500 / 700, "€/100 km"),
        }
        self.assertEqual(ids.keys(), expected.keys())
        self.assertEqual(len(fleet.readings), 2)
        registry = entity_registry.async_get(hass)
        links = connection.send_result.call_args.args[1]["fleet_history_urls"]
        volume_link = parse_qs(urlsplit(links["total_liters"]).query)
        self.assertEqual(volume_link["end_date"], [end.isoformat()])
        for field, (value, unit) in expected.items():
            state = hass.states.get(ids[field])
            self.assertAlmostEqual(float(state.state), value)
            self.assertEqual(state.attributes["unit_of_measurement"], unit)
            self.assertIsNone(registry.async_get(ids[field]).config_entry_id)
            self.assertEqual(
                parse_qs(urlsplit(links[field]).query)["entity_id"], [ids[field]]
            )

        async def history():
            """Read the recorded hourly aggregates after all pending updates."""
            await hass.async_block_till_done()
            await recorder.async_block_till_done()
            return await recorder.async_add_executor_job(
                statistics_during_period,
                hass,
                _START,
                end + _HOUR,
                set(ids.values()),
                "hour",
                None,
                {"state", "mean"},
            )

        stats = await history()
        self.assertEqual(stats.keys(), set(ids.values()))
        volume = ids["total_liters"]
        self.assertEqual([row["state"] for row in stats[volume]], [40, 50])
        for field in ("days_since_last_refueling", "average_days_since_last_refueling"):
            self.assertEqual(stats[ids[field]][0]["mean"], 2 / 24)

        tracked = [volume, car.entity_ids["total_liters"]]

        def recorded_ids():
            """Use database row IDs to detect a destructive rebuild on reload."""
            with recorder.get_session() as session:
                return set(
                    session.execute(
                        select(Statistics.id, Statistics.created_ts)
                        .join(StatisticsMeta)
                        .where(StatisticsMeta.statistic_id.in_(tracked))
                    )
                )

        before = await recorder.async_add_executor_job(recorded_ids)
        self.assertEqual(len(before), 4)
        hass.config_entries.async_update_entry(
            entries[0], data={**entries[0].data, "finalized": True}
        )
        await asyncio.gather(
            *(hass.config_entries.async_reload(entry.entry_id) for entry in entries)
        )
        self.assertEqual(await history(), stats)
        self.assertEqual(await recorder.async_add_executor_job(recorded_ids), before)
        car, van = (entry.runtime_data for entry in entries)
        self.assertTrue(hass.states.get(car.entity_ids["value"]).attributes["finalized"])
        self.assertFalse(hass.states.get(van.entity_ids["value"]).attributes["finalized"])
        self.assertEqual(_meter_payload(car, hass=hass)["fleet_history_urls"], links)
        websocket_card_add_reading(
            hass,
            connection,
            {
                "id": 2,
                "type": f"{DOMAIN}/card/add",
                "entity_id": car.entity_ids["value"],
                "timestamp": (end + _HOUR).isoformat(),
                "value": 1300,
                "liters": 10,
            },
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(connection.send_error.call_args.args[1], "meter_finalized")
        self.assertEqual(car.latest_reading.timestamp, end)
        await van.async_update_reading(
            _START,
            500,
            _START,
            fields={"liters": 30, "amount": 60, "trip_distance": 400},
        )
        stats = await history()
        self.assertEqual([row["state"] for row in stats[volume]], [50, 60])
        hass.config_entries.async_update_entry(
            entries[0], data={**entries[0].data, "finalized": False}
        )
        await hass.config_entries.async_reload(entries[0].entry_id)
        car = entries[0].runtime_data
        self.assertFalse(hass.states.get(car.entity_ids["value"]).attributes["finalized"])
        await car.async_delete_reading(end)
        stats = await history()
        self.assertEqual([row["state"] for row in stats[volume]], [40])

        devices = device_registry.async_get(hass)
        device_id = registry.async_get(van.entity_ids["value"]).device_id
        devices.async_update_device(
            device_id, disabled_by=device_registry.DeviceEntryDisabler.USER
        )
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(volume).state), 10)
        single = _meter_payload(car, hass=hass)
        self.assertEqual(single["comparison_history_urls"], {})
        self.assertEqual(single["fleet_history_urls"], {})
        self.assertFalse(single["fleet_history_pending"])
        self.assertTrue(single["history_urls"]["total_liters"])
        devices.async_update_device(device_id, disabled_by=None)
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(volume).state), 40)
        await hass.config_entries.async_set_disabled_by(
            entries[0].entry_id, ConfigEntryDisabler.USER
        )
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(volume).state), 30)
        await hass.config_entries.async_set_disabled_by(
            entries[1].entry_id, ConfigEntryDisabler.USER
        )
        self.assertEqual(await history(), {})
        self.assertEqual(hass.states.get(volume).state, "unknown")
        await hass.config_entries.async_set_disabled_by(entries[0].entry_id, None)
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(volume).state), 10)
        self.assertEqual(fleet.entity_ids, ids)

    async def test_fleet_links_wait_for_recorder_commit(self) -> None:
        """Only offer fleet links once Home Assistant's hourly history query can read them."""
        hass = self.hass
        entry, empty = await self._setup_fleet("car", "van")
        await hass.async_block_till_done()
        meter = entry.runtime_data
        pending = hass.loop.create_future()
        with patch.object(
            self.recorder, "async_get_commit_future", return_value=pending
        ):
            await meter.async_add_reading(
                1000, _START, fields={**_RECEIPT, "trip_distance": 400}
            )
            await meter.async_add_reading(1500, _START + 2 * _HOUR, fields=_RECEIPT)
            await hass.async_block_till_done()
        # An enabled vehicle counts even before its first refueling.
        self.assertTrue(_meter_payload(meter, hass=hass)["fleet_history_pending"])
        with patch.object(empty, "disabled_by", ConfigEntryDisabler.USER):
            single = _meter_payload(meter, hass=hass)
            self.assertFalse(single["fleet_history_pending"])
            self.assertEqual(single["fleet_history_urls"], {})
        connection = Mock()
        connection.user.is_admin = True
        websocket_fleet_history(
            hass, connection, {"id": 1, "type": f"{DOMAIN}/fuel/history"}
        )
        await asyncio.sleep(0)
        connection.send_result.assert_not_called()
        await self.recorder.async_block_till_done()
        pending.set_result(None)
        await hass.async_block_till_done(wait_background_tasks=True)
        urls = connection.send_result.call_args.args[1]
        self.assertFalse(_meter_payload(meter, hass=hass)["fleet_history_pending"])
        for field in ("total_liters", "average_consumption"):
            query = parse_qs(urlsplit(urls[field]).query)
            start = datetime.fromisoformat(query["start_date"][0]) - _HOUR
            await ws_handle_get_statistics_during_period(
                hass,
                connection,
                {
                    "id": 2,
                    "start_time": start.isoformat(),
                    "end_time": query["end_date"][0],
                    "statistic_ids": query["entity_id"],
                    "period": "hour",
                    "types": {"mean", "state"},
                },
            )
            result = json.loads(connection.send_message.call_args.args[0])["result"]
            self.assertEqual(len(result[query["entity_id"][0]]), 2)

    async def test_vehicle_upgrade_and_dated_sensor_history(self) -> None:
        """Upgrade an existing vehicle and verify its backfilled and edited history."""
        hass, recorder = self.hass, self.recorder
        entry = ConfigEntry(
            data=_DATA,
            discovery_keys=MappingProxyType({}),
            domain=DOMAIN,
            minor_version=1,
            options={},
            source="user",
            subentries_data=None,
            title="Car",
            unique_id="car",
            version=6,
        )
        with patch.object(hass.config_entries, "async_setup"):
            await hass.config_entries.async_add(entry)
        meter = entry.runtime_data = FuelMeter(hass, entry, entry.title)
        await meter.async_add_reading(
            1000, _START, fields={**_RECEIPT, "trip_distance": 400}
        )
        end = _START + 2 * _HOUR
        await meter.async_add_reading(
            1500, end, fields={"liters": 30, "amount": 45, "fuel_type": "Super E10"}
        )
        platform = entity_platform.EntityPlatform(
            hass=hass,
            logger=logging.getLogger(__name__),
            domain="sensor",
            platform_name=DOMAIN,
            platform=sensor_platform,
            scan_interval=timedelta(seconds=30),
            entity_namespace=None,
        )
        self.addAsyncCleanup(platform.async_reset)
        original_fields = {
            "value",
            "distance",
            "liters",
            "amount",
            "fuel_type",
            "consumption",
            "price_per_liter",
            "total_liters",
            "total_amount",
            "total_distance",
            "average_consumption",
            "average_price_per_liter",
            "average_cost_per_100km",
        }
        original_sensors = [
            item for item in sensor_platform.FUEL_SENSORS if item.key in original_fields
        ]
        with (
            patch.object(entity_platform.PlatformData, "async_load_translations"),
            patch.object(sensor_platform, "FUEL_SENSORS", original_sensors),
        ):
            self.assertTrue(await platform.async_setup_entry(entry))
        original_ids = meter.entity_ids.copy()
        self.assertEqual(original_ids.keys(), original_fields)
        await recorder.async_block_till_done()
        await platform.async_reset()

        # Load the same entry from its original receipts, without adding a new reading.
        hass.data[DOMAIN] = {}
        with (
            patch.object(hass.config_entries, "async_forward_entry_setups"),
            patch.object(entity_platform.PlatformData, "async_load_translations"),
        ):
            self.assertTrue(await integration.async_setup_entry(hass, entry))
            self.assertTrue(await platform.async_setup_entry(entry))
        meter = entry.runtime_data
        ids = meter.entity_ids
        self.assertEqual({key: ids[key] for key in original_fields}, original_ids)
        self.assertEqual(len(ids), 16)
        registry = entity_registry.async_get(hass)
        self.assertEqual(
            len({registry.async_get(eid).device_id for eid in ids.values()}), 1
        )
        self.assertEqual(hass.states.get(ids["fuel_type"]).state, "Super E10")
        self.assertEqual(float(hass.states.get(ids["consumption"]).state), 6)
        links = _meter_payload(meter)["history_urls"]
        self.assertEqual(len(links), 16)
        fuel_end = parse_qs(urlsplit(links["fuel_type"]).query)["end_date"][0]
        numeric_end = parse_qs(urlsplit(links["value"]).query)["end_date"][0]
        self.assertEqual(datetime.fromisoformat(fuel_end), end + _HOUR)
        self.assertEqual(datetime.fromisoformat(numeric_end), end)
        for field, value in {
            "days_since_last_refueling": 2 / 24,
            "average_days_since_last_refueling": 2 / 24,
            "cost_per_100km": 9,
            "total_liters": 70,
            "total_amount": 113.40,
            "total_distance": 900,
            "average_consumption": 7000 / 900,
            "average_price_per_liter": 1.62,
            "average_cost_per_100km": 12.6,
        }.items():
            self.assertAlmostEqual(float(hass.states.get(ids[field]).state), value)

        async def history():
            """Read the actual recorder graphs after pending tasks have completed."""
            await recorder.async_block_till_done()
            stats = await recorder.async_add_executor_job(
                statistics_during_period,
                hass,
                _START,
                end + _HOUR,
                set(ids.values()),
                "hour",
                None,
                {"min", "max", "mean", "state", "sum"},
            )
            changes = await recorder.async_add_executor_job(
                get_significant_states,
                hass,
                _START - _HOUR,
                datetime.fromisoformat(fuel_end),
                [ids["fuel_type"]],
            )
            return stats, changes.get(ids["fuel_type"], [])

        stats, changes = await history()
        self.assertEqual([row["state"] for row in stats[ids["value"]]], [1250, 1500])
        self.assertEqual([row["sum"] for row in stats[ids["value"]]], [250, 500])
        for field, expected in {
            "total_liters": [55, 70],
            "total_amount": [90.90, 113.40],
            "total_distance": [650, 900],
        }.items():
            rows = stats[ids[field]]
            self.assertEqual([row["state"] for row in rows], expected)
            self.assertEqual([row["sum"] for row in rows], expected)
        self.assertAlmostEqual(
            stats[ids["average_consumption"]][0]["mean"], (3 * 10 + 7000 / 900) / 4
        )
        self.assertAlmostEqual(stats[ids["average_price_per_liter"]][0]["mean"], 1.6875)
        self.assertAlmostEqual(stats[ids["average_cost_per_100km"]][0]["mean"], 15.975)
        self.assertEqual(stats[ids["liters"]][0]["mean"], 37.5)
        self.assertEqual(stats[ids["distance"]][0]["mean"], 425)
        self.assertAlmostEqual(stats[ids["price_per_liter"]][0]["mean"], 1.6575)
        self.assertAlmostEqual(stats[ids["cost_per_100km"]][0]["mean"], 15.075)
        self.assertEqual([row.state for row in changes], ["Super E5", "Super E10"])
        self.assertEqual(changes[1].last_updated, end)

        await meter.async_add_reading(1000, _START + _HOUR, fields=_RECEIPT)
        stats, _ = await history()
        for field, expected in (("consumption", 10), ("cost_per_100km", 17.1)):
            rows = stats[ids[field]]
            self.assertEqual(
                [row["start"] for row in rows], [_START.timestamp(), end.timestamp()]
            )
            self.assertAlmostEqual(rows[0]["mean"], expected)

        await meter.async_add_reading(
            1200, _START + _HOUR, fields={**_RECEIPT, "fuel_type": "Diesel"}
        )
        stats, changes = await history()
        self.assertEqual(
            [row.state for row in changes], ["Super E5", "Diesel", "Super E10"]
        )
        self.assertEqual(stats[ids["distance"]][1]["mean"], 250)
        self.assertAlmostEqual(stats[ids["cost_per_100km"]][1]["mean"], 24.6)
        self.assertEqual(stats[ids["total_liters"]][1]["state"], 110)
        self.assertAlmostEqual(
            stats[ids["average_price_per_liter"]][1]["mean"], (1.71 + 181.80 / 110) / 2
        )
        self.assertAlmostEqual(stats[ids["average_cost_per_100km"]][1]["mean"], 21.5)
        self.assertAlmostEqual(
            stats[ids["average_consumption"]][1]["mean"], (8000 / 600 + 11000 / 900) / 2
        )
        await meter.async_delete_reading(end)
        stats, changes = await history()
        self.assertEqual([row.state for row in changes], ["Super E5", "Diesel"])
        self.assertEqual(len(stats[ids["value"]]), 1)
        self.assertEqual(stats[ids["liters"]][0]["mean"], 40)
        self.assertEqual(stats[ids["consumption"]][0]["mean"], 15)
        self.assertAlmostEqual(stats[ids["cost_per_100km"]][0]["mean"], 25.65)
        self.assertEqual(stats[ids["total_distance"]][0]["state"], 600)
        self.assertAlmostEqual(stats[ids["average_price_per_liter"]][0]["mean"], 1.71)
        self.assertAlmostEqual(stats[ids["average_cost_per_100km"]][0]["mean"], 19.95)
        self.assertAlmostEqual(
            stats[ids["average_consumption"]][0]["mean"], (10 + 8000 / 600) / 2
        )
        await meter.async_update_reading(
            _START + _HOUR,
            1200,
            _START + _HOUR,
            fields={**_RECEIPT, "fuel_type": "Diesel", "full_tank": False},
        )
        stats, _ = await history()
        self.assertEqual(hass.states.get(ids["consumption"]).state, "unknown")
        self.assertEqual([row["mean"] for row in stats[ids["consumption"]]], [10])
        self.assertEqual(hass.states.get(ids["cost_per_100km"]).state, "unknown")
        self.assertEqual([row["mean"] for row in stats[ids["cost_per_100km"]]], [17.1])
        connection = Mock()
        connection.user.permissions.check_entity.return_value = True
        message = {
            "id": 1, "value": 1500, "timestamp": end.isoformat(), **_RECEIPT, "full_tank": True
        }
        entry._async_set_state(hass, ConfigEntryState.LOADED, None)
        await websocket_card_add_reading.__wrapped__(
            hass, connection, {**message, "entity_id": ids["liters"]}
        )
        connection.send_error.assert_called_once()
        self.assertEqual(len(meter.readings), 2)
        await websocket_card_add_reading.__wrapped__(
            hass, connection, {**message, "entity_id": ids["value"]}
        )
        connection.send_result.assert_called_once()
        self.assertEqual(meter.latest_reading.distance, 300)
        stats, _ = await history()
        self.assertEqual(float(hass.states.get(ids["consumption"]).state), 16)
        self.assertEqual([row["mean"] for row in stats[ids["consumption"]]], [13, 16])
        self.assertAlmostEqual(float(hass.states.get(ids["cost_per_100km"]).state), 27.36)
        costs = stats[ids["cost_per_100km"]]
        self.assertAlmostEqual(costs[0]["mean"], 22.23)
        self.assertAlmostEqual(costs[1]["mean"], 27.36)
        await meter.async_add_reading(
            None, end, fields={"trip_distance": 300, "liters": 20}
        )
        stats, changes = await history()
        self.assertEqual(changes[-1].state, "unknown")
        for field in (
            "value", "amount", "price_per_liter", "total_amount", "cost_per_100km"
        ):
            self.assertEqual(hass.states.get(ids[field]).state, "unknown")
            self.assertTrue(all(row["start"] < end.timestamp() for row in stats[ids[field]]))
        self.assertEqual(float(hass.states.get(ids["consumption"]).state), 12)
        self.assertEqual([row["mean"] for row in stats[ids["consumption"]]], [11, 12])
        self.assertEqual([row["mean"] for row in stats[ids["cost_per_100km"]]], [17.1])
        await meter.async_delete_reading(end)
        await meter.async_delete_reading(_START + _HOUR)
        await meter.async_delete_reading(_START)
        stats, changes = await history()
        self.assertFalse(stats)
        self.assertFalse(changes)

        # A historical fuel grade must be recoverable even after all live rows are gone.
        await meter.async_add_reading(1000, _START, fields={"liters": 20, "trip_distance": 250})
        await meter.async_add_reading(1500, end, fields={"liters": 40})
        _, changes = await history()
        self.assertFalse(changes)
        self.assertEqual(hass.states.get(ids["fuel_type"]).state, "unknown")
        await meter.async_update_reading(
            _START, 1000, _START,
            fields={"liters": 20, "trip_distance": 250, "fuel_type": "Diesel"},
        )
        _, changes = await history()
        self.assertEqual([row.state for row in changes], ["Diesel", "unknown"])
        self.assertEqual([row.last_updated for row in changes], [_START, end])
