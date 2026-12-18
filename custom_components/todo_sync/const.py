"""Constants for the Todo Sync integration."""

from __future__ import annotations

DOMAIN = "todo_sync"

# Config / options keys
CONF_NAME = "name"
CONF_ENTITIES = "entities"
CONF_SYNC_INTERVAL = "sync_interval"
CONF_FORCE_REFRESH = "force_refresh"
CONF_SYNC_DELETIONS = "sync_deletions"
CONF_SYNC_DUE_DATE = "sync_due_date"
CONF_SYNC_DESCRIPTION = "sync_description"

# Defaults
DEFAULT_NAME = "Shared Tasks"
DEFAULT_SYNC_INTERVAL = 120  # seconds
MIN_SYNC_INTERVAL = 30
MAX_SYNC_INTERVAL = 3600
DEFAULT_FORCE_REFRESH = True
DEFAULT_SYNC_DELETIONS = True
DEFAULT_SYNC_DUE_DATE = True
DEFAULT_SYNC_DESCRIPTION = True

# Storage
STORAGE_VERSION = 1
STORAGE_KEY_PREFIX = f"{DOMAIN}_store"

# Debounce delay (seconds) for reactive state_changed triggers
STATE_CHANGE_DEBOUNCE_SECONDS = 2.0

# Services
SERVICE_SYNC_NOW = "sync_now"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

# Todo item statuses
STATUS_NEEDS_ACTION = "needs_action"
STATUS_COMPLETED = "completed"
