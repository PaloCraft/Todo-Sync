"""Sensor entities for Todo Sync."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import TodoSyncCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Todo Sync sensors from a config entry."""
    coordinator: TodoSyncCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            TodoSyncActiveTasksSensor(coordinator, entry),
            TodoSyncLastSyncSensor(coordinator, entry),
        ]
    )


class _TodoSyncBaseSensor(CoordinatorEntity[TodoSyncCoordinator], SensorEntity):
    """Shared base sensor attaching entities to the Sync Group device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TodoSyncCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the base sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=coordinator.group_name,
            manufacturer="Todo Sync",
            model="To-do List Sync Group",
            entry_type=DeviceEntryType.SERVICE,
        )


class TodoSyncActiveTasksSensor(_TodoSyncBaseSensor):
    """Reports the number of active synced tasks and diagnostic sync metadata."""

    _attr_translation_key = "synced_tasks"
    _attr_icon = "mdi:sync"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: TodoSyncCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the active tasks count sensor."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_synced_tasks"

    @property
    def native_value(self) -> int:
        """Return number of currently active synced tasks."""
        if self.coordinator.data is None:
            return 0
        return self.coordinator.data.active_tasks

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return detailed sync status attributes."""
        data = self.coordinator.data
        if data is None:
            return {}
        return {
            "completed_tasks": data.completed_tasks,
            "total_tracked": data.total_tracked,
            "synced_entities": data.entities,
            "last_sync_status": data.last_sync_status,
            "last_error": data.last_error,
            "last_changes": data.last_changes,
        }


class TodoSyncLastSyncSensor(_TodoSyncBaseSensor):
    """Reports the timestamp of the last successful sync."""

    _attr_translation_key = "last_sync"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: TodoSyncCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the last sync timestamp sensor."""
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_last_sync"

    @property
    def native_value(self) -> datetime | None:
        """Return UTC timestamp of the last successful sync."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.last_sync
