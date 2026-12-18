"""Button entity for triggering an immediate Todo Sync cycle."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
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
    """Set up Todo Sync button from a config entry."""
    coordinator: TodoSyncCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([TodoSyncNowButton(coordinator, entry)])


class TodoSyncNowButton(CoordinatorEntity[TodoSyncCoordinator], ButtonEntity):
    """Button to immediately refresh and synchronize all lists in the group."""

    _attr_has_entity_name = True
    _attr_translation_key = "sync_now"
    _attr_icon = "mdi:sync"

    def __init__(
        self,
        coordinator: TodoSyncCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the Sync Now button."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_sync_now"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=coordinator.group_name,
            manufacturer="Todo Sync",
            model="To-do List Sync Group",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_press(self) -> None:
        """Trigger a forced refresh and sync."""
        await self.coordinator.async_sync_now(force_refresh=True)
