"""Rewrite Energy Dashboard references without duplicating configured sources."""

from __future__ import annotations

from typing import Any

_PREFERENCE_LISTS = (
    "energy_sources",
    "device_consumption",
    "device_consumption_gas",
    "device_consumption_water",
)
_SOURCE_KEYS = {"stat_energy_from", "stat_energy_to", "stat_consumption"}
_REFERENCE_KEYS = _SOURCE_KEYS | {"included_in_stat"}


def _configured_sources(value: Any, statistic_ids: set[str]) -> set[str]:
    """Find configured sources among the candidate IDs, including legacy grid lists."""
    sources: set[str] = set()
    if isinstance(value, list):
        for item in value:
            sources.update(_configured_sources(item, statistic_ids))
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in _SOURCE_KEYS and isinstance(item, str) and item in statistic_ids:
                sources.add(item)
            elif isinstance(item, (list, dict)):
                sources.update(_configured_sources(item, statistic_ids))
    return sources


def _replace_references(value: Any, old_ids: set[str], new_id: str) -> Any:
    """Copy the preference data with only exact meter references changed."""
    if isinstance(value, list):
        return [_replace_references(item, old_ids, new_id) for item in value]
    if isinstance(value, dict):
        return {
            key: new_id
            if key in _REFERENCE_KEYS and isinstance(item, str) and item in old_ids
            else _replace_references(item, old_ids, new_id)
            for key, item in value.items()
        }
    return value


def energy_source_update(
    preferences: dict | None, old_ids: set[str], target_id: str
) -> dict:
    """Return changed preference lists, preserving separately configured sources."""
    if not preferences or not old_ids:
        return {}
    sources = _configured_sources(preferences, old_ids | {target_id})
    if len(sources) > 1:
        return {}

    update = {}
    for key in _PREFERENCE_LISTS:
        if key in preferences:
            previous = preferences[key]
            current = _replace_references(previous, old_ids, target_id)
            if current != previous:
                update[key] = current
    return update
