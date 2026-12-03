"""Exercise the dashboard upgrade with Home Assistant's SQLite recorder."""

from __future__ import annotations

import asyncio
import logging
import unittest
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

try:
    from homeassistant import loader
    from homeassistant.bootstrap import async_from_config_dict
    from homeassistant.components.energy.data import async_get_manager
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.db_schema import Statistics, StatisticsMeta
    from homeassistant.components.recorder.history import get_significant_states
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.components.recorder.tasks import StatisticsTask
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers import entity_platform, entity_registry
    from sqlalchemy import select

    from custom_components.manual_energy_metering import sensor as sensor_platform
    from custom_components.manual_energy_metering.const import DOMAIN
    from custom_components.manual_energy_metering.meter import ManualEnergyMetering
    from custom_components.manual_energy_metering.websocket_api import _meter_payload
except ModuleNotFoundError as err:
    if err.name != "homeassistant":
        raise
    raise unittest.SkipTest("Home Assistant is required for recorder tests") from err


class EntityStatisticsUpgradeTests(unittest.IsolatedAsyncioTestCase):
    """Verify that an existing meter keeps its preferences and hourly totals."""

    async def test_upgrade_preserves_dashboard_sources_and_backfills_entities(
        self,
    ) -> None:
        """Switch existing gas sources to their entity IDs after copying both histories."""
        hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        self.addAsyncCleanup(hass.async_stop, force=True)
        self.assertIs(
            await async_from_config_dict(
                {
                    "recorder": {"auto_purge": False, "commit_interval": 0},
                    "sensor": {},
                    "http": {"server_port": 0, "server_host": "127.0.0.1"},
                },
                hass,
            ),
            hass,
        )
        await hass.async_start()
        recorder = get_instance(hass)
        await asyncio.wait_for(recorder.async_recorder_ready.wait(), timeout=10)
        entries = hass.config_entries

        entry = ConfigEntry(
            data={"meter_type": "gas", "meter_id": "meter", "unit": "m³"},
            discovery_keys=MappingProxyType({}),
            domain=DOMAIN,
            minor_version=1,
            options={},
            source="user",
            subentries_data=None,
            title="Gas Meter",
            unique_id="meter",
            version=6,
        )
        with patch.object(entries, "async_setup"):
            await entries.async_add(entry)
        meter = ManualEnergyMetering(hass, entry, entry.title)
        start = datetime(2026, 1, 1, tzinfo=UTC)
        middle = start + timedelta(hours=1)
        end = middle + timedelta(hours=1)
        await meter.async_add_reading(100, start)
        await meter.async_add_reading(104, end)
        await meter.async_set_converted_statistics(True)
        recorder.async_adjust_statistics(meter.statistic_id, middle, 1, "m³")
        await recorder.async_block_till_done()

        legacy_id = meter.statistic_id
        legacy_converted_id = meter.converted_statistic_id
        energy_manager = await async_get_manager(hass)
        await energy_manager.async_update(
            {
                "energy_sources": [
                    {
                        "type": "gas",
                        "stat_energy_from": legacy_id,
                        "stat_cost": "sensor.gas_cost",
                    }
                ],
                "device_consumption": [
                    {"stat_consumption": legacy_converted_id, "name": "Gas in kWh"},
                    {
                        "stat_consumption": "sensor.unrelated",
                        "included_in_stat": legacy_converted_id,
                    },
                ],
            }
        )
        await energy_manager._store.async_save(energy_manager.data)

        registry = entity_registry.async_get(hass)
        entity_id = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            meter.meter_id,
            config_entry=entry,
            suggested_object_id="renamed_gas",
        ).entity_id
        meter = entry.runtime_data = ManualEnergyMetering(hass, entry, entry.title)
        await meter.async_load()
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
        with patch.object(entity_platform.PlatformData, "async_load_translations"):
            self.assertTrue(await platform.async_setup_entry(entry))
        converted_id = registry.async_get_entity_id(
            "sensor", DOMAIN, meter.secondary_sensor_id("kWh")
        )

        async def wait_for_dashboard_source(statistic_id: str) -> None:
            """Wait for the primary source's registry or recorder reconciliation."""
            async with asyncio.timeout(10):
                while (
                    energy_manager.data["energy_sources"][0]["stat_energy_from"]
                    != statistic_id
                ):
                    await asyncio.sleep(0.01)

        async def wait_for_meter_history() -> None:
            """Wait for both entity histories to finish importing or reconciling."""
            async with asyncio.timeout(10):
                while (
                    meter.energy_statistic_id("m³") != entity_id
                    or meter.energy_statistic_id("kWh") != converted_id
                ):
                    await asyncio.sleep(0.01)

        await wait_for_dashboard_source(entity_id)
        async with asyncio.timeout(10):
            while (
                energy_manager.data["device_consumption"][0]["stat_consumption"]
                != converted_id
            ):
                await asyncio.sleep(0.01)

        self.assertEqual(
            energy_manager.data["energy_sources"][0]["stat_energy_from"], entity_id
        )
        self.assertEqual(
            energy_manager.data["energy_sources"][0]["stat_cost"], "sensor.gas_cost"
        )
        self.assertEqual(
            energy_manager.data["device_consumption"][1],
            {"stat_consumption": "sensor.unrelated", "included_in_stat": converted_id},
        )
        self.assertEqual(
            registry.async_get(entity_id).device_id,
            registry.async_get(converted_id).device_id,
        )
        payload = _meter_payload(meter)
        self.assertEqual(payload["energy_statistic_id"], entity_id)
        self.assertEqual(
            parse_qs(urlsplit(payload["statistics_history_url"]).query)["entity_id"],
            [entity_id],
        )

        async def hourly_rows() -> dict:
            """Read both dashboard sources and their entity histories from SQLite."""
            await recorder.async_block_till_done()
            return await recorder.async_add_executor_job(
                statistics_during_period,
                hass,
                start,
                end,
                {entity_id, converted_id, legacy_id, legacy_converted_id},
                "hour",
                None,
                {"state", "sum"},
            )

        rows = await hourly_rows()
        self.assertEqual([row["state"] for row in rows[entity_id]], [102, 104])
        self.assertEqual([row["sum"] for row in rows[entity_id]], [2, 5])
        self.assertEqual([row["sum"] for row in rows[legacy_id]], [2, 5])
        self.assertAlmostEqual(
            rows[converted_id][-1]["sum"], rows[legacy_converted_id][-1]["sum"]
        )

        recorder.async_adjust_statistics(entity_id, start, 0.5, "m³")
        await recorder.async_block_till_done()

        def creation_times() -> list[float]:
            """Read creation timestamps to detect unnecessary replacement on reload."""
            with recorder.get_session() as session:
                return list(
                    session.scalars(
                        select(Statistics.created_ts)
                        .join(
                            StatisticsMeta, Statistics.metadata_id == StatisticsMeta.id
                        )
                        .where(StatisticsMeta.statistic_id == entity_id)
                        .order_by(Statistics.start_ts)
                    )
                )

        created = await recorder.async_add_executor_job(creation_times)
        await platform.async_reset()
        meter = entry.runtime_data = ManualEnergyMetering(hass, entry, entry.title)
        await meter.async_load()
        with patch.object(entity_platform.PlatformData, "async_load_translations"):
            self.assertTrue(await platform.async_setup_entry(entry))
        await wait_for_meter_history()
        rows = await hourly_rows()
        self.assertEqual(await recorder.async_add_executor_job(creation_times), created)
        self.assertEqual([row["sum"] for row in rows[entity_id]], [2.5, 5.5])
        self.assertEqual([row["sum"] for row in rows[legacy_id]], [2, 5])
        self.assertEqual(
            energy_manager.data["energy_sources"][0]["stat_energy_from"], entity_id
        )

        await meter.async_add_reading(101, middle)
        rows = await hourly_rows()
        self.assertEqual([row["state"] for row in rows[entity_id]], [101, 104])
        self.assertEqual([row["sum"] for row in rows[entity_id]], [1, 4])
        await meter.async_delete_reading(end)
        rows = await hourly_rows()
        self.assertEqual([row["sum"] for row in rows[entity_id]], [1])
        self.assertEqual([row["sum"] for row in rows[legacy_id]], [1])

        hass.states.async_set(
            "sensor.other_counter",
            "5",
            {"state_class": "total_increasing", "unit_of_measurement": "kWh"},
        )
        next_bucket = datetime.now(UTC).replace(
            minute=55, second=0, microsecond=0
        ) + timedelta(hours=1)
        recorder.queue_task(StatisticsTask(next_bucket, False))
        await recorder.async_block_till_done()
        state_history = await recorder.async_add_executor_job(
            get_significant_states,
            hass,
            start,
            next_bucket,
            [entity_id, converted_id, "sensor.other_counter"],
        )
        self.assertEqual(set(state_history), {"sensor.other_counter"})
        short_term = await recorder.async_add_executor_job(
            statistics_during_period,
            hass,
            next_bucket,
            next_bucket + timedelta(minutes=5),
            {entity_id, converted_id, "sensor.other_counter"},
            "5minute",
            None,
            {"sum"},
        )
        self.assertEqual(set(short_term), {"sensor.other_counter"})

        registry.async_update_entity(entity_id, new_entity_id="sensor.updated_gas")
        entity_id = "sensor.updated_gas"
        await wait_for_dashboard_source(entity_id)
        rows = await hourly_rows()
        self.assertEqual([row["sum"] for row in rows[entity_id]], [1])

        await platform.async_reset()
        registry.async_update_entity(entity_id, new_entity_id="sensor.reloaded_gas")
        entity_id = "sensor.reloaded_gas"
        with (
            patch.object(
                recorder, "entity_filter", lambda candidate: candidate != entity_id
            ),
            patch.object(entity_platform.PlatformData, "async_load_translations"),
        ):
            meter = entry.runtime_data = ManualEnergyMetering(hass, entry, entry.title)
            await meter.async_load()
            self.assertTrue(await platform.async_setup_entry(entry))
            await wait_for_dashboard_source(legacy_id)
            await meter.async_add_reading(102, middle)
            await meter.async_add_reading(105, end)
            rows = await hourly_rows()
            self.assertEqual([row["sum"] for row in rows[legacy_id]], [2, 5])
            self.assertEqual([row["sum"] for row in rows[entity_id]], [1])

        await platform.async_reset()
        meter = entry.runtime_data = ManualEnergyMetering(hass, entry, entry.title)
        await meter.async_load()
        with patch.object(entity_platform.PlatformData, "async_load_translations"):
            self.assertTrue(await platform.async_setup_entry(entry))
        await wait_for_dashboard_source(entity_id)
        self.assertEqual(
            [row["sum"] for row in (await hourly_rows())[entity_id]], [2, 5]
        )

        registry.async_update_entity(
            entity_id, disabled_by=entity_registry.RegistryEntryDisabler.USER
        )
        await wait_for_dashboard_source(legacy_id)
        await meter.async_add_reading(107, end)
        rows = await hourly_rows()
        self.assertEqual([row["sum"] for row in rows[legacy_id]], [2, 7])
        self.assertEqual([row["sum"] for row in rows[entity_id]], [2, 5])
