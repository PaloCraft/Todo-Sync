"""The Todo Sync integration."""

from __future__ import annotations

import logging
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.core import CoreState, Event, HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from .const import ATTR_CONFIG_ENTRY_ID, DOMAIN, SERVICE_SYNC_NOW
from .coordinator import TodoSyncCoordinator, async_remove_storage

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BUTTON]

SERVICE_SYNC_NOW_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Todo Sync from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    coordinator = TodoSyncCoordinator(hass, entry)
    await coordinator.async_initialize()
    hass.data[DOMAIN][entry.entry_id] = coordinator

    # During Home Assistant startup, external todo integrations (like Google
    # Tasks) may still be finishing their initial load. Defer the first sync
    # until HA is fully started so we never see half-loaded lists.
    if hass.state is CoreState.running:
        await coordinator.async_config_entry_first_refresh()
    else:
        coordinator.async_set_updated_data(coordinator._last_good_data)  # noqa: SLF001

        async def _on_ha_started(_event: Event) -> None:
            await coordinator.async_sync_now()

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_ha_started)
        )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    _async_register_services(hass)
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a Todo Sync config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    coordinator: TodoSyncCoordinator | None = hass.data.get(DOMAIN, {}).pop(
        entry.entry_id, None
    )
    if coordinator is not None:
        await coordinator.async_shutdown_listeners()

    if not hass.data.get(DOMAIN):
        hass.services.async_remove(DOMAIN, SERVICE_SYNC_NOW)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete persisted UID mapping storage when the user removes a Sync Group."""
    await async_remove_storage(hass, entry.entry_id)


def _async_register_services(hass: HomeAssistant) -> None:
    """Register domain-level actions if not already registered."""
    if hass.services.has_service(DOMAIN, SERVICE_SYNC_NOW):
        return

    async def _handle_sync_now(call: ServiceCall) -> None:
        entry_id: str | None = call.data.get(ATTR_CONFIG_ENTRY_ID)
        coordinators: dict[str, TodoSyncCoordinator] = hass.data.get(DOMAIN, {})
        if entry_id:
            coordinator = coordinators.get(entry_id)
            if coordinator is None:
                _LOGGER.warning("No Todo Sync entry found with ID %s", entry_id)
                return
            await coordinator.async_sync_now(force_refresh=True)
            return

        for coordinator in list(coordinators.values()):
            await coordinator.async_sync_now(force_refresh=True)

    hass.services.async_register(
        DOMAIN,
        SERVICE_SYNC_NOW,
        _handle_sync_now,
        schema=SERVICE_SYNC_NOW_SCHEMA,
    )
