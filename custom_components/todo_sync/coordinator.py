"""Coordinator and Home Assistant todo backend adapter for Todo Sync."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any

from homeassistant.components.todo import TodoListEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ENTITIES,
    CONF_FORCE_REFRESH,
    CONF_NAME,
    CONF_SYNC_DELETIONS,
    CONF_SYNC_DESCRIPTION,
    CONF_SYNC_DUE_DATE,
    CONF_SYNC_INTERVAL,
    DEFAULT_FORCE_REFRESH,
    DEFAULT_NAME,
    DEFAULT_SYNC_DELETIONS,
    DEFAULT_SYNC_DESCRIPTION,
    DEFAULT_SYNC_DUE_DATE,
    DEFAULT_SYNC_INTERVAL,
    DOMAIN,
    STATE_CHANGE_DEBOUNCE_SECONDS,
    STATUS_COMPLETED,
    STATUS_NEEDS_ACTION,
    STORAGE_KEY_PREFIX,
    STORAGE_VERSION,
)
from .sync_engine import (
    EntityCapabilities,
    SyncOptions,
    SyncState,
    SyncStats,
    TodoBackend,
    TodoItemData,
    TodoSyncEngine,
)

_LOGGER = logging.getLogger(__name__)

# Ignore state_changed events fired within this window after our own mutations.
_SELF_MUTATION_COOLDOWN_SECONDS = 3.0


@dataclass
class SyncCoordinatorData:
    """Data exposed by TodoSyncCoordinator to sensors and diagnostics."""

    active_tasks: int = 0
    completed_tasks: int = 0
    total_tracked: int = 0
    last_sync: datetime | None = None
    last_sync_status: str = "pending"
    last_error: str | None = None
    last_changes: dict[str, int] = field(default_factory=dict)
    entities: list[str] = field(default_factory=list)


class HATodoBackend(TodoBackend):
    """Home Assistant service-based implementation of TodoBackend."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise the HA backend."""
        self.hass = hass
        self._mutated = False

    @property
    def mutated(self) -> bool:
        """Return whether any write service was invoked during the current cycle."""
        return self._mutated

    def reset_mutated(self) -> None:
        """Reset mutation tracking before a sync cycle."""
        self._mutated = False

    def ensure_entities_available(self, entities: list[str]) -> None:
        """Verify all configured entities exist and are available."""
        unavailable: list[str] = []
        for entity_id in entities:
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                unavailable.append(entity_id)
        if unavailable:
            raise UpdateFailed(
                f"Skipping sync because entities are unavailable: {', '.join(unavailable)}"
            )

    async def refresh_entities(self, entities: list[str]) -> None:
        """Ask Home Assistant to refresh cloud/polled todo entities."""
        try:
            await self.hass.services.async_call(
                "homeassistant",
                "update_entity",
                {"entity_id": entities},
                blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Force refresh failed for %s: %s", entities, err)

    async def get_capabilities(self, entity_id: str) -> EntityCapabilities:
        """Read supported_features bitmask from Home Assistant entity state."""
        state = self.hass.states.get(entity_id)
        if state is None:
            return EntityCapabilities()
        features = int(state.attributes.get("supported_features", 0))
        return EntityCapabilities(
            supports_create=bool(features & TodoListEntityFeature.CREATE_TODO_ITEM),
            supports_delete=bool(features & TodoListEntityFeature.DELETE_TODO_ITEM),
            supports_update=bool(features & TodoListEntityFeature.UPDATE_TODO_ITEM),
            supports_due_date=bool(
                features & TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
            ),
            supports_due_datetime=bool(
                features & TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
            ),
            supports_description=bool(
                features & TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
            ),
        )

    async def get_items(self, entity_id: str) -> list[TodoItemData]:
        """Fetch both active and completed items from a HA todo entity."""
        response = await self.hass.services.async_call(
            "todo",
            "get_items",
            {
                "entity_id": entity_id,
                "status": [STATUS_NEEDS_ACTION, STATUS_COMPLETED],
            },
            blocking=True,
            return_response=True,
        )
        if not isinstance(response, dict) or entity_id not in response:
            raise UpdateFailed(
                f"Unexpected response from todo.get_items for {entity_id}"
            )
        raw_items = response[entity_id].get("items", [])
        return [
            TodoItemData.from_raw(raw)
            for raw in raw_items
            if isinstance(raw, dict) and "uid" in raw
        ]

    async def add_item(
        self,
        entity_id: str,
        summary: str,
        due: str | None = None,
        description: str | None = None,
    ) -> None:
        """Create a new item via todo.add_item."""
        caps = await self.get_capabilities(entity_id)
        service_data: dict[str, Any] = {
            "entity_id": entity_id,
            "item": summary,
        }
        if due:
            self._apply_due_field(service_data, due, caps)
        if description and caps.supports_description:
            service_data["description"] = description

        self._mutated = True
        await self.hass.services.async_call(
            "todo",
            "add_item",
            service_data,
            blocking=True,
        )

    async def update_item(
        self,
        entity_id: str,
        uid: str,
        *,
        rename: str | None = None,
        status: str | None = None,
        due: str | None = None,
        set_due: bool = False,
        description: str | None = None,
        set_description: bool = False,
    ) -> None:
        """Update an existing item by UID via todo.update_item."""
        caps = await self.get_capabilities(entity_id)
        service_data: dict[str, Any] = {
            "entity_id": entity_id,
            "item": uid,
        }
        if rename is not None:
            service_data["rename"] = rename
        if status is not None:
            service_data["status"] = status
        if set_due:
            if due is None:
                # Attempt to clear due date; some integrations accept None, others reject it.
                if caps.supports_due_datetime:
                    service_data["due_datetime"] = None
                elif caps.supports_due_date:
                    service_data["due_date"] = None
            else:
                self._apply_due_field(service_data, due, caps)
        if set_description and caps.supports_description:
            service_data["description"] = description or ""

        self._mutated = True
        try:
            await self.hass.services.async_call(
                "todo",
                "update_item",
                service_data,
                blocking=True,
            )
        except (ServiceValidationError, HomeAssistantError) as err:
            # If clearing due_date=None was rejected by a strict backend, retry
            # the remaining updates without the null due field.
            if set_due and due is None:
                fallback = {
                    k: v
                    for k, v in service_data.items()
                    if k not in ("due_date", "due_datetime")
                }
                if len(fallback) > 2:
                    _LOGGER.debug(
                        "Entity %s rejected clearing due date (%s); retrying other fields",
                        entity_id,
                        err,
                    )
                    await self.hass.services.async_call(
                        "todo",
                        "update_item",
                        fallback,
                        blocking=True,
                    )
                    return
                _LOGGER.debug(
                    "Entity %s does not support clearing due date via update_item: %s",
                    entity_id,
                    err,
                )
                return
            raise

    async def remove_item(self, entity_id: str, uid: str) -> None:
        """Delete an item by UID via todo.remove_item."""
        self._mutated = True
        await self.hass.services.async_call(
            "todo",
            "remove_item",
            {
                "entity_id": entity_id,
                "item": uid,
            },
            blocking=True,
        )

    @staticmethod
    def _apply_due_field(
        service_data: dict[str, Any],
        due: str,
        caps: EntityCapabilities,
    ) -> None:
        """Attach either due_datetime or due_date depending on format and support."""
        is_datetime = "T" in due or " " in due
        if is_datetime and caps.supports_due_datetime:
            service_data["due_datetime"] = due
        elif caps.supports_due_date:
            service_data["due_date"] = due[:10] if len(due) >= 10 else due
        elif caps.supports_due_datetime:
            service_data["due_datetime"] = f"{due[:10]}T00:00:00"


class TodoSyncCoordinator(DataUpdateCoordinator[SyncCoordinatorData]):
    """Manages scheduled, reactive, and manual sync cycles for one Sync Group."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise the coordinator."""
        self.entry = entry
        self.group_name: str = self._get_setting(CONF_NAME, DEFAULT_NAME)
        self.entities: list[str] = list(self._get_setting(CONF_ENTITIES, []))
        self.force_refresh: bool = bool(
            self._get_setting(CONF_FORCE_REFRESH, DEFAULT_FORCE_REFRESH)
        )
        self.sync_options = SyncOptions(
            sync_deletions=bool(
                self._get_setting(CONF_SYNC_DELETIONS, DEFAULT_SYNC_DELETIONS)
            ),
            sync_due_date=bool(
                self._get_setting(CONF_SYNC_DUE_DATE, DEFAULT_SYNC_DUE_DATE)
            ),
            sync_description=bool(
                self._get_setting(CONF_SYNC_DESCRIPTION, DEFAULT_SYNC_DESCRIPTION)
            ),
        )
        interval_seconds = int(
            self._get_setting(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL)
        )

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(seconds=interval_seconds),
        )

        self._store: Store[dict[str, Any]] = Store(
            hass,
            STORAGE_VERSION,
            f"{STORAGE_KEY_PREFIX}.{entry.entry_id}",
        )
        self._sync_state: SyncState = SyncState()
        self._state_loaded = False
        self._backend = HATodoBackend(hass)
        self._sync_lock = asyncio.Lock()
        self._suppress_until: float = 0.0
        self._unsub_state_listener: Callable[[], None] | None = None
        self._unsub_debounce: Callable[[], None] | None = None
        self._last_good_data = SyncCoordinatorData(entities=list(self.entities))

    def _get_setting(self, key: str, default: Any) -> Any:
        """Read config setting from options first, then data, then default."""
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    async def async_initialize(self) -> None:
        """Load persisted state and attach reactive state change listeners."""
        raw = await self._store.async_load()
        self._sync_state = SyncState.from_dict(raw)
        self._state_loaded = True

        if self._sync_state.last_sync:
            try:
                parsed_ts = datetime.fromisoformat(self._sync_state.last_sync)
            except ValueError:
                parsed_ts = None
            self._last_good_data.last_sync = parsed_ts

        self._last_good_data.total_tracked = len(self._sync_state.records)
        self._last_good_data.active_tasks = sum(
            1
            for rec in self._sync_state.records.values()
            if rec.snapshot.status == STATUS_NEEDS_ACTION
        )
        self._last_good_data.completed_tasks = (
            self._last_good_data.total_tracked - self._last_good_data.active_tasks
        )

        # Trigger a fast debounced sync whenever a synced entity changes in HA
        # (for example, checking off a task on an HA dashboard).
        if self.entities:
            self._unsub_state_listener = async_track_state_change_event(
                self.hass,
                self.entities,
                self._handle_entity_state_change,
            )

    @callback
    def _handle_entity_state_change(self, event: Event) -> None:
        """Schedule a debounced sync after an external entity state change."""
        if self._sync_lock.locked() or time.monotonic() < self._suppress_until:
            return

        new_state = event.data.get("new_state")
        if new_state is None or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return

        if self._unsub_debounce is not None:
            self._unsub_debounce()
            self._unsub_debounce = None

        @callback
        def _trigger_debounced_sync(_now: datetime) -> None:
            self._unsub_debounce = None
            self.hass.async_create_task(
                self.async_sync_now(force_refresh=False),
                name=f"todo_sync_reactive_{self.entry.entry_id}",
            )

        self._unsub_debounce = async_call_later(
            self.hass,
            STATE_CHANGE_DEBOUNCE_SECONDS,
            _trigger_debounced_sync,
        )

    async def async_sync_now(self, *, force_refresh: bool | None = None) -> None:
        """Run an immediate sync and update all listening entities."""
        result = await self._run_sync(
            force_refresh=self.force_refresh if force_refresh is None else force_refresh
        )
        self.async_set_updated_data(result)

    async def _async_update_data(self) -> SyncCoordinatorData:
        """Scheduled polling entrypoint called by DataUpdateCoordinator."""
        return await self._run_sync(force_refresh=self.force_refresh)

    async def _run_sync(self, *, force_refresh: bool) -> SyncCoordinatorData:
        """Execute one serialised sync cycle."""
        async with self._sync_lock:
            if not self._state_loaded:
                raw = await self._store.async_load()
                self._sync_state = SyncState.from_dict(raw)
                self._state_loaded = True

            self._backend.reset_mutated()
            try:
                if force_refresh and self.entities:
                    await self._backend.refresh_entities(self.entities)

                self._backend.ensure_entities_available(self.entities)

                engine = TodoSyncEngine(
                    backend=self._backend,
                    entities=self.entities,
                    state=self._sync_state,
                    options=self.sync_options,
                )
                stats: SyncStats = await engine.sync()
                await self._store.async_save(self._sync_state.to_dict())

                if self._backend.mutated:
                    self._suppress_until = (
                        time.monotonic() + _SELF_MUTATION_COOLDOWN_SECONDS
                    )

                now_utc = datetime.now(timezone.utc)
                self._last_good_data = SyncCoordinatorData(
                    active_tasks=stats.active_tasks,
                    completed_tasks=stats.completed_tasks,
                    total_tracked=stats.total_tracked,
                    last_sync=now_utc,
                    last_sync_status="ok",
                    last_error=None,
                    last_changes=stats.to_dict(),
                    entities=list(self.entities),
                )
                return self._last_good_data

            except UpdateFailed as err:
                _LOGGER.warning("Todo Sync '%s': %s", self.group_name, err)
                return SyncCoordinatorData(
                    active_tasks=self._last_good_data.active_tasks,
                    completed_tasks=self._last_good_data.completed_tasks,
                    total_tracked=self._last_good_data.total_tracked,
                    last_sync=self._last_good_data.last_sync,
                    last_sync_status="skipped",
                    last_error=str(err),
                    last_changes=self._last_good_data.last_changes,
                    entities=list(self.entities),
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.exception(
                    "Todo Sync '%s' encountered an error during sync",
                    self.group_name,
                )
                return SyncCoordinatorData(
                    active_tasks=self._last_good_data.active_tasks,
                    completed_tasks=self._last_good_data.completed_tasks,
                    total_tracked=self._last_good_data.total_tracked,
                    last_sync=self._last_good_data.last_sync,
                    last_sync_status="error",
                    last_error=str(err),
                    last_changes=self._last_good_data.last_changes,
                    entities=list(self.entities),
                )

    async def async_shutdown_listeners(self) -> None:
        """Detach event listeners and pending timers."""
        if self._unsub_state_listener is not None:
            self._unsub_state_listener()
            self._unsub_state_listener = None
        if self._unsub_debounce is not None:
            self._unsub_debounce()
            self._unsub_debounce = None


async def async_remove_storage(hass: HomeAssistant, entry_id: str) -> None:
    """Remove persisted sync store when a config entry is deleted."""
    store: Store[dict[str, Any]] = Store(
        hass,
        STORAGE_VERSION,
        f"{STORAGE_KEY_PREFIX}.{entry_id}",
    )
    await store.async_remove()
