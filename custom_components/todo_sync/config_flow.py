"""Config flow and options flow for Todo Sync."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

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
    MAX_SYNC_INTERVAL,
    MIN_SYNC_INTERVAL,
)


def _dedupe_entities(entities: list[str]) -> list[str]:
    """Deduplicate entity IDs while preserving user-selected order."""
    seen: set[str] = set()
    result: list[str] = []
    for entity_id in entities:
        if entity_id not in seen:
            seen.add(entity_id)
            result.append(entity_id)
    return result


def _build_schema(
    defaults: dict[str, Any],
    *,
    include_name: bool = True,
) -> vol.Schema:
    """Build config/options schema with Home Assistant UI selectors."""
    fields: dict[Any, Any] = {}

    if include_name:
        fields[vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, DEFAULT_NAME))] = (
            selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
            )
        )

    fields[
        vol.Required(CONF_ENTITIES, default=defaults.get(CONF_ENTITIES, []))
    ] = selector.EntitySelector(
        selector.EntitySelectorConfig(
            domain="todo",
            multiple=True,
        )
    )

    fields[
        vol.Required(
            CONF_SYNC_INTERVAL,
            default=defaults.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL),
        )
    ] = selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=MIN_SYNC_INTERVAL,
            max=MAX_SYNC_INTERVAL,
            step=10,
            unit_of_measurement="s",
            mode=selector.NumberSelectorMode.BOX,
        )
    )

    fields[
        vol.Required(
            CONF_FORCE_REFRESH,
            default=defaults.get(CONF_FORCE_REFRESH, DEFAULT_FORCE_REFRESH),
        )
    ] = selector.BooleanSelector()

    fields[
        vol.Required(
            CONF_SYNC_DELETIONS,
            default=defaults.get(CONF_SYNC_DELETIONS, DEFAULT_SYNC_DELETIONS),
        )
    ] = selector.BooleanSelector()

    fields[
        vol.Required(
            CONF_SYNC_DUE_DATE,
            default=defaults.get(CONF_SYNC_DUE_DATE, DEFAULT_SYNC_DUE_DATE),
        )
    ] = selector.BooleanSelector()

    fields[
        vol.Required(
            CONF_SYNC_DESCRIPTION,
            default=defaults.get(CONF_SYNC_DESCRIPTION, DEFAULT_SYNC_DESCRIPTION),
        )
    ] = selector.BooleanSelector()

    return vol.Schema(fields)


def _validate_user_input(user_input: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate entities list and normalize numeric fields."""
    errors: dict[str, str] = {}
    cleaned = dict(user_input)
    entities = _dedupe_entities(list(cleaned.get(CONF_ENTITIES, [])))
    cleaned[CONF_ENTITIES] = entities

    if len(entities) < 2:
        errors[CONF_ENTITIES] = "min_two_lists"

    if CONF_NAME in cleaned:
        name = str(cleaned[CONF_NAME]).strip()
        if not name:
            errors[CONF_NAME] = "empty_name"
        cleaned[CONF_NAME] = name

    cleaned[CONF_SYNC_INTERVAL] = int(
        cleaned.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL)
    )
    return cleaned, errors


class TodoSyncConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Todo Sync."""

    VERSION = 1

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle the initial step where the user picks todo lists to sync."""
        errors: dict[str, str] = {}

        if user_input is not None:
            cleaned, errors = _validate_user_input(user_input)
            if not errors:
                # Prevent duplicate config entries with the exact same entity set.
                unique_id = "|".join(sorted(cleaned[CONF_ENTITIES]))
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=cleaned[CONF_NAME],
                    data=cleaned,
                )

            return self.async_show_form(
                step_id="user",
                data_schema=_build_schema(cleaned, include_name=True),
                errors=errors,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_build_schema({}, include_name=True),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return TodoSyncOptionsFlow()


class TodoSyncOptionsFlow(OptionsFlow):
    """Handle options for an existing Todo Sync group."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Manage the options for a Sync Group."""
        errors: dict[str, str] = {}
        current: dict[str, Any] = {
            **self.config_entry.data,
            **self.config_entry.options,
        }

        if user_input is not None:
            cleaned, errors = _validate_user_input(user_input)
            if not errors:
                return self.async_create_entry(title="", data=cleaned)

            return self.async_show_form(
                step_id="init",
                data_schema=_build_schema(cleaned, include_name=False),
                errors=errors,
            )

        return self.async_show_form(
            step_id="init",
            data_schema=_build_schema(current, include_name=False),
            errors=errors,
        )
