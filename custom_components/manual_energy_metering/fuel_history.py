"""Publish vehicle measurements and dated fuel changes to Home Assistant Recorder."""

from __future__ import annotations

import logging
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import batched, pairwise, zip_longest
from operator import attrgetter

from homeassistant.components.recorder.core import Recorder
from homeassistant.components.recorder.db_schema import (
    States,
    StatesMeta,
    Statistics,
    StatisticsShortTerm,
)
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.tasks import RecorderTask
from homeassistant.components.recorder.util import session_scope
from homeassistant.const import STATE_UNKNOWN
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from .fuel import FuelGap, FuelReading, history_too_long
from .interpolation import ONE_HOUR, Reading

type _Series = tuple[Reading | FuelGap, ...]
_LOGGER = logging.getLogger(__name__)


def first_known_value(points: _Series) -> float | None:
    """Find the register baseline after any leading gaps."""
    return next((point.value for point in points if point.value is not None), None)


def _hour(point: datetime) -> datetime:
    """Return the UTC start of the hour containing a reading."""
    return point.replace(minute=0, second=0, microsecond=0)


def has_isolated_endpoint(
    points: Sequence[Reading[float | None] | FuelGap], field: str = "value"
) -> bool:
    """Identify a final measurement that needs its own hourly row after a gap."""
    return bool(
        points
        and getattr(points[-1], field) is not None
        and (len(points) == 1 or getattr(points[-2], field) is None)
    )


def _changed_hours(previous: _Series, current: _Series) -> Iterator[datetime]:
    """Stream distinct UTC hours in order, keeping only receipt boundaries in memory."""
    changed = {_hour(point.timestamp) for point in set(previous) ^ set(current)}
    for points in (previous, current):
        if has_isolated_endpoint(points):
            changed.add(_hour(points[-1].timestamp))
    ranges = [(start, start + ONE_HOUR) for start in changed]
    for left, right in set(pairwise(previous)) ^ set(pairwise(current)):
        if left.value is not None:
            ranges.append((_hour(left.timestamp), right.timestamp))

    next_hour = None
    for start, end in sorted(ranges):
        if next_hour is None or next_hour < start:
            next_hour = start
        while next_hour < end:
            yield next_hour
            next_hour += ONE_HOUR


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
            if left.timestamp >= start and has_isolated_endpoint(points):
                values.append(left.value)
            break
        right = points[index]
        begin = max(start, left.timestamp)
        finish = min(end, right.timestamp)
        first = last = left.value
        if right.value is not None:
            duration = (right.timestamp - left.timestamp).total_seconds()
            delta = right.value - left.value
            first += delta * ((begin - left.timestamp).total_seconds() / duration)
            if finish == right.timestamp:
                last = right.value
            else:
                last += delta * ((finish - left.timestamp).total_seconds() / duration)
        # Most hours fall entirely within a single interval between purchases.
        if begin == start and finish == end:
            if baseline is not None:
                return StatisticData(start=start, state=last, sum=last - baseline)
            return StatisticData(
                start=start,
                mean=(first + last) / 2,
                min=min(first, last),
                max=max(first, last),
            )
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
    """Reconcile the affected hours of a vehicle or fleet sensor in one transaction."""

    metadata: StatisticMetaData
    points: _Series
    previous: _Series | None
    baseline: float | None

    def run(self, instance: Recorder) -> None:
        """Preserve matching history on attachment and patch only changed hours on edits."""
        entity_id = self.metadata["statistic_id"]
        if history_too_long(self.points):
            # Keep legacy receipts available for correction without expanding their span.
            _LOGGER.warning("Skipping excessive vehicle history for %s", entity_id)
            return
        with session_scope(session=instance.get_session()) as session:
            manager = instance.statistics_meta_manager
            existing = manager.get_many(session, statistic_ids={entity_id})
            _, metadata_id = manager.update_or_add(session, self.metadata, existing)
            if (
                self.previous is None
                and entity_id in existing
                and self._matches_recorded_history(session, metadata_id)
            ):
                return
            rebuild = (
                self.previous is None
                or history_too_long(self.previous)
                or entity_id not in existing
                or (
                    self.baseline is not None
                    and first_known_value(self.previous)
                    != first_known_value(self.points)
                )
            )
            if rebuild:
                session.execute(
                    delete(Statistics).where(Statistics.metadata_id == metadata_id)
                )
                session.execute(
                    delete(StatisticsShortTerm).where(
                        StatisticsShortTerm.metadata_id == metadata_id
                    )
                )

            hours = _changed_hours(() if rebuild else self.previous, self.points)
            for chunk in batched(hours, 1000 if rebuild else 500):
                if not rebuild:
                    session.execute(
                        delete(Statistics).where(
                            Statistics.metadata_id == metadata_id,
                            Statistics.start_ts.in_(
                                [hour.timestamp() for hour in chunk]
                            ),
                        )
                    )

                rows = list(self._rows(metadata_id, chunk))
                if rows:
                    session.execute(insert(Statistics.__table__), rows)

    def _matches_recorded_history(self, session: Session, metadata_id: int) -> bool:
        """Verify all stored hours, including gaps and corrections inside the time span.

        A restart has no previous series in memory. Compare in bounded batches so a
        matching history stays readable and a missing or stale row triggers a rebuild.
        """
        fields = (
            ("state", "sum") if self.baseline is not None else ("mean", "min", "max")
        )
        query = (
            select(Statistics.start_ts, *(getattr(Statistics, key) for key in fields))
            .where(Statistics.metadata_id == metadata_id)
            .order_by(Statistics.start_ts)
        )
        expected = self._rows(metadata_id, _changed_hours((), self.points))
        with session.execute(query).yield_per(1000) as stored:
            for actual, row in zip_longest(stored, expected):
                if actual is None or row is None:
                    return False
                if actual != (row["start_ts"], *(row[key] for key in fields)):
                    return False
        return True

    def _rows(self, metadata_id: int, hours: Iterable[datetime]) -> Iterator[dict]:
        """Yield only covered hours and preserve gaps after deletions."""
        for start in hours:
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
        """Replace live updates with dated states, reusing attributes when available."""
        with session_scope(session=instance.get_session()) as session:
            metadata_id = instance.states_meta_manager.get(
                self.entity_id, session, True
            )
            if metadata_id is None:
                if not any(reading.fuel_type for reading in self.readings):
                    return
                metadata = StatesMeta(entity_id=self.entity_id)
                session.add(metadata)
                session.flush()
                metadata_id = metadata.metadata_id
            rows = session.execute(
                select(States.state_id, States.attributes_id)
                .where(States.metadata_id == metadata_id)
                .order_by(States.state_id.desc())
            ).all()
            attributes_id = rows[0].attributes_id if rows else None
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
                        attributes_id=attributes_id,
                        state=reading.fuel_type or STATE_UNKNOWN,
                        last_updated_ts=timestamp,
                        last_changed_ts=timestamp,
                    )
                )
                previous = reading.fuel_type
