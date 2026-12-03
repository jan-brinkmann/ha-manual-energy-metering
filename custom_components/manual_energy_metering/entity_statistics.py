"""Give meter entities a recorder history derived from dated readings."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from typing import Any

from homeassistant.components.recorder.core import Recorder
from homeassistant.components.recorder.db_schema import Statistics, StatisticsShortTerm
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import PlatformCompiledStatistics
from homeassistant.components.recorder.tasks import RecorderTask
from homeassistant.components.recorder.util import session_scope
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import DATA_RECORDER
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

_LOGGER = logging.getLogger(__name__)


class _MeterSensorRecorderPlatform:
    """Keep the normal sensor recorder hooks and skip compiling manual meter rows."""

    def __init__(self, platform: Any) -> None:
        """Wrap the sensor platform for this Home Assistant instance only."""
        self.platform = platform
        self.entity_ids: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        """Forward other recorder hooks to the sensor platform."""
        return getattr(self.platform, name)

    def compile_statistics(
        self,
        hass: HomeAssistant,
        session: Session,
        start: datetime,
        end: datetime,
        custom_units_for_entities: dict[str, dict[str | None, str]],
    ) -> PlatformCompiledStatistics:
        """Prevent live sensor states from overwriting the imported meter statistics."""
        compiled = self.platform.compile_statistics(
            hass, session, start, end, custom_units_for_entities
        )
        return PlatformCompiledStatistics(
            [
                result
                for result in compiled.platform_stats
                if result["meta"]["statistic_id"] not in self.entity_ids
            ],
            compiled.current_metadata,
        )


@dataclass(slots=True)
class ManageEntityStatistics(RecorderTask):
    """Add or remove a meter's entity ID from the recorder compiler's exclusions."""

    entity_id: str
    managed: bool
    commit_before = False

    def run(self, instance: Recorder) -> None:
        """Change the compiler on the recorder thread, where it is registered."""
        platforms = instance.hass.data[DATA_RECORDER].recorder_platforms
        platform = platforms.get(SENSOR_DOMAIN)
        if self.managed:
            if not isinstance(platform, _MeterSensorRecorderPlatform):
                if platform is None:
                    from homeassistant.components.sensor import recorder

                    platform = recorder
                platform = _MeterSensorRecorderPlatform(platform)
                platforms[SENSOR_DOMAIN] = platform
            platform.entity_ids.add(self.entity_id)
        elif isinstance(platform, _MeterSensorRecorderPlatform):
            platform.entity_ids.discard(self.entity_id)
            if not platform.entity_ids:
                platforms[SENSOR_DOMAIN] = platform.platform


@dataclass(slots=True)
class ReplaceEntityStatistics(RecorderTask):
    """Atomically backfill a meter entity while retaining its legacy statistics."""

    metadata: StatisticMetaData
    legacy_id: str
    batches: tuple[Iterable[StatisticData], ...]
    complete: Callable[[bool], None]

    def run(self, instance: Recorder) -> None:
        """Publish the entity rows and notify the event loop after the commit."""
        try:
            self._replace(instance)
        except Exception:
            _LOGGER.exception("Could not backfill %s", self.metadata["statistic_id"])
            instance.hass.loop.call_soon_threadsafe(self.complete, False)
        else:
            instance.hass.loop.call_soon_threadsafe(self.complete, True)

    def _replace(self, instance: Recorder) -> None:
        """Replace the live-state aggregates with dated rows in one transaction."""
        entity_id = self.metadata["statistic_id"]
        with session_scope(session=instance.get_session()) as session:
            manager = instance.statistics_meta_manager
            metadata = manager.get_many(
                session, statistic_ids={entity_id, self.legacy_id}
            )
            _, entity_metadata_id = manager.update_or_add(
                session, self.metadata, metadata
            )
            archived = metadata.get(self.legacy_id)
            calculated = {
                row["start"].timestamp(): {
                    "metadata_id": entity_metadata_id,
                    "start_ts": row["start"].timestamp(),
                    "state": row.get("state"),
                    "sum": row.get("sum"),
                }
                for batch in self.batches
                for row in batch
            }
            if (
                archived
                and archived[1]["unit_of_measurement"]
                == self.metadata["unit_of_measurement"]
            ):
                # Preserve dashboard edits, imported gaps, and the original sum baseline.
                archived_rows = session.execute(
                    select(
                        Statistics.start_ts, Statistics.sum, Statistics.last_reset_ts
                    ).where(Statistics.metadata_id == archived[0])
                )
                rows = {
                    start: {
                        "metadata_id": entity_metadata_id,
                        "start_ts": start,
                        "state": calculated.get(start, {}).get("state"),
                        "sum": total,
                        "last_reset_ts": last_reset,
                    }
                    for start, total, last_reset in archived_rows
                }
            else:
                rows = calculated

            previous = metadata.get(entity_id)
            if (
                previous
                and previous[1]["name"]
                and previous[1]["unit_of_measurement"]
                == self.metadata["unit_of_measurement"]
            ):
                self._update_hourly_rows(session, entity_metadata_id, rows)
            else:
                # Replace any aggregates left by Home Assistant's state compiler.
                session.execute(
                    delete(Statistics).where(
                        Statistics.metadata_id == entity_metadata_id
                    )
                )
            session.execute(
                delete(StatisticsShortTerm).where(
                    StatisticsShortTerm.metadata_id == entity_metadata_id
                )
            )
            for chunk in batched(rows.values(), 1000):
                session.execute(insert(Statistics), chunk)

    @staticmethod
    def _update_hourly_rows(
        session: Session, metadata_id: int, rows: dict[float, dict[str, Any]]
    ) -> None:
        """Write changed hours and leave only new hours in the pending inserts."""
        stale = []
        changed = []
        existing_rows = session.execute(
            select(
                Statistics.id,
                Statistics.start_ts,
                Statistics.state,
                Statistics.sum,
                Statistics.last_reset_ts,
            ).where(Statistics.metadata_id == metadata_id)
        )
        for row_id, start, state, total, last_reset in existing_rows:
            row = rows.pop(start, None)
            if row is None:
                stale.append(row_id)
            elif state is not None and row["state"] == state:
                # A manual sum correction remains valid for an unchanged register value.
                continue
            elif (row["state"], row["sum"], row.get("last_reset_ts")) != (
                state,
                total,
                last_reset,
            ):
                changed.append(
                    {
                        "id": row_id,
                        "state": row["state"],
                        "sum": row["sum"],
                        "last_reset_ts": row.get("last_reset_ts"),
                    }
                )

        for chunk in batched(stale, 500):
            session.execute(delete(Statistics).where(Statistics.id.in_(chunk)))
        for chunk in batched(changed, 1000):
            session.execute(update(Statistics), list(chunk))
