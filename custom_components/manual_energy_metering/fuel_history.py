"""Publish vehicle measurements and dated fuel changes to Home Assistant Recorder."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from itertools import batched, pairwise
from operator import attrgetter

from homeassistant.components.recorder.core import Recorder
from homeassistant.components.recorder.db_schema import (
    States,
    Statistics,
    StatisticsShortTerm,
)
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.tasks import RecorderTask
from homeassistant.components.recorder.util import session_scope
from homeassistant.const import STATE_UNKNOWN
from sqlalchemy import delete, insert, select, update

from .fuel import FuelGap, FuelReading
from .interpolation import ONE_HOUR, Reading, interpolate_ordered_value

type _Series = tuple[Reading | FuelGap, ...]


def first_known_value(points: _Series) -> float | None:
    """Find the register baseline after any leading gaps."""
    return next((point.value for point in points if point.value is not None), None)


def _hour(point: datetime) -> datetime:
    """Return the UTC start of the hour containing a reading."""
    return point.replace(minute=0, second=0, microsecond=0)


def _changed_hours(previous: _Series, current: _Series) -> set[datetime]:
    """Include changed segments and isolated endpoints, even when a gap is removed."""
    changed = {_hour(point.timestamp) for point in set(previous) ^ set(current)}
    for points in (previous, current):
        if points and (len(points) == 1 or points[-2].value is None):
            changed.add(_hour(points[-1].timestamp))
    for left, right in set(pairwise(previous)) ^ set(pairwise(current)):
        if left.value is None:
            continue
        start = _hour(left.timestamp)
        while start < right.timestamp:
            changed.add(start)
            start += ONE_HOUR
    return changed


def _hourly_value(
    points: _Series, start: datetime, *, baseline: float | None = None
) -> StatisticData | None:
    """Aggregate only known intervals, holding the last value until a gap begins."""
    end = start + ONE_HOUR
    index = max(0, bisect_right(points, start, key=attrgetter("timestamp")) - 1)
    values: list[float] = []
    segments: list[tuple[float, float]] = []
    while index < len(points) and points[index].timestamp < end:
        left = points[index]
        index += 1
        if left.value is None:
            continue
        if index == len(points):
            # A continuous segment already included its final point in the previous hour.
            if left.timestamp >= start and (
                index == 1 or points[index - 2].value is None
            ):
                values.append(left.value)
            break
        right = points[index]
        begin = max(start, left.timestamp)
        finish = min(end, right.timestamp)
        first = last = left.value
        if right.value is not None:
            first = interpolate_ordered_value((left, right), begin)
            last = interpolate_ordered_value((left, right), finish)
            assert first is not None and last is not None
        values.extend((first, last))
        segments.append((first / 2 + last / 2, (finish - begin).total_seconds()))

    if not values:
        return None
    if baseline is not None:
        return StatisticData(start=start, state=values[-1], sum=values[-1] - baseline)
    duration = sum(seconds for _, seconds in segments)
    mean = (
        sum(value * (seconds / duration) for value, seconds in segments)
        if duration
        else values[-1]
    )
    return StatisticData(start=start, mean=mean, min=min(values), max=max(values))


@dataclass(slots=True)
class FuelStatistics(RecorderTask):
    """Replace the affected hours of one vehicle sensor in a single transaction."""

    metadata: StatisticMetaData
    points: _Series
    previous: _Series | None
    baseline: float | None

    def run(self, instance: Recorder) -> None:
        """Rebuild on attachment or a changed first register reading, otherwise patch hours."""
        entity_id = self.metadata["statistic_id"]
        with session_scope(session=instance.get_session()) as session:
            manager = instance.statistics_meta_manager
            existing = manager.get_many(session, statistic_ids={entity_id})
            _, metadata_id = manager.update_or_add(session, self.metadata, existing)
            if (
                self.previous is None
                or entity_id not in existing
                or (
                    self.baseline is not None
                    and first_known_value(self.previous)
                    != first_known_value(self.points)
                )
            ):
                session.execute(
                    delete(Statistics).where(Statistics.metadata_id == metadata_id)
                )
                session.execute(
                    delete(StatisticsShortTerm).where(
                        StatisticsShortTerm.metadata_id == metadata_id
                    )
                )
                hours = _changed_hours((), self.points)
            else:
                hours = _changed_hours(self.previous, self.points)
                for chunk in batched(hours, 500):
                    session.execute(
                        delete(Statistics).where(
                            Statistics.metadata_id == metadata_id,
                            Statistics.start_ts.in_(
                                [hour.timestamp() for hour in chunk]
                            ),
                        )
                    )

            for chunk in batched(self._rows(metadata_id, hours), 1000):
                session.execute(insert(Statistics), list(chunk))

    def _rows(self, metadata_id: int, hours: set[datetime]) -> Iterator[dict]:
        """Yield only covered hours and preserve gaps after deletions."""
        for start in sorted(hours):
            row = _hourly_value(self.points, start, baseline=self.baseline)
            if row is not None:
                row.pop("start")
                yield {"metadata_id": metadata_id, "start_ts": start.timestamp(), **row}


@dataclass(slots=True)
class FuelTypeHistory(RecorderTask):
    """Record categorical changes at the actual refueling times, subject to retention."""

    entity_id: str
    readings: tuple[FuelReading, ...]

    def run(self, instance: Recorder) -> None:
        """Replace live updates with dated states and retain the sensor's attributes."""
        with session_scope(session=instance.get_session()) as session:
            metadata_id = instance.states_meta_manager.get(
                self.entity_id, session, True
            )
            if metadata_id is None:
                return
            rows = session.execute(
                select(States.state_id, States.attributes_id)
                .where(States.metadata_id == metadata_id)
                .order_by(States.state_id.desc())
            ).all()
            if not rows:
                return
            for chunk in batched((row.state_id for row in rows), 500):
                session.execute(
                    update(States)
                    .where(States.old_state_id.in_(chunk))
                    .values(old_state_id=None)
                )
                session.execute(delete(States).where(States.state_id.in_(chunk)))
            instance.states_manager.evict_purged_entity_ids({self.entity_id})
            previous = None
            for reading in self.readings:
                if reading.fuel_type == previous:
                    continue
                timestamp = reading.timestamp.timestamp()
                session.add(
                    States(
                        metadata_id=metadata_id,
                        attributes_id=rows[0].attributes_id,
                        state=reading.fuel_type or STATE_UNKNOWN,
                        last_updated_ts=timestamp,
                        last_changed_ts=timestamp,
                    )
                )
                previous = reading.fuel_type
