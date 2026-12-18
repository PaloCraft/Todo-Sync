<p align="center">
  <img src="custom_components/todo_sync/brand/icon.png" alt="Todo Sync Icon" width="128" height="128" />
</p>

# Todo Sync for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Validate](https://github.com/PaloCraft/Todo-Sync/actions/workflows/validate.yml/badge.svg)](https://github.com/PaloCraft/Todo-Sync/actions/workflows/validate.yml)

Keep two or more Home Assistant `todo.*` lists synchronized automatically — built to solve sharing **Google Tasks** lists between personal Google accounts (for example, between you and your partner), while also working with Local To-do, Microsoft To Do, Todoist, CalDAV, and any other Home Assistant `todo` integration.

## Features

- **UID-based N-way sync:** Tracks each task's platform `uid` and last-synced snapshot inside Home Assistant's persistent `.storage`, preventing duplicate loops and safely syncing renames, notes, due dates, completions, and deletions.
- **Check off once, completed everywhere:** Checking off a task on any synced list automatically marks it **completed** on every other list in the group.
- **Voice & phone friendly:** Includes an optional **Force refresh** setting (enabled by default) that calls `homeassistant.update_entity` before each sync so tasks added via Gemini / Google Assistant / phone pull every 1–2 minutes instead of waiting for Google Tasks' 30-minute default poll.
- **Safe initial sync:** Existing identical active tasks are paired instead of duplicated, and historical already-completed tasks are ignored so old history is never copied over.
- **Outage-safe:** If any synced list is `unavailable` or fails to load, the sync cycle aborts cleanly without touching any tasks.
- **100% UI-configured:** Full Config Flow & Options Flow, plus a **Synced Tasks** sensor, **Last Sync** timestamp sensor, **Sync Now** button, and `todo_sync.sync_now` action.

---

## Installation

### Via HACS (Recommended)
1. Open **HACS** in Home Assistant.
2. Click the three-dots menu (top right) → **Custom repositories**.
3. Add `https://github.com/PaloCraft/Todo-Sync` with category **Integration**.
4. Search for **Todo Sync**, click **Download**, and restart Home Assistant.

### Manual Installation
1. Copy `custom_components/todo_sync` into your Home Assistant `<config>/custom_components/todo_sync` folder.
2. Restart Home Assistant.

---

## Setup Guide: Syncing Google Tasks Between Two Accounts

### 1. Connect Both Google Accounts to Home Assistant
Use Home Assistant's built-in **Google Tasks** integration to connect both accounts:

1. In [Google Cloud Console](https://console.cloud.google.com/), create a free project (no billing required) and enable the **Google Tasks API**.
2. Under **APIs & Services → OAuth consent screen**:
   - Choose **External**, fill in an app name and your email, and save.
   - **Important:** Click **Publish App** (move from *Testing* to *In Production*). You do **not** need Google verification for personal use — publishing simply stops Google from expiring your OAuth refresh tokens every 7 days.
3. Under **Credentials → Create Credentials → OAuth client ID**, create a **Web application** client with Authorized Redirect URI:
   ```
   https://my.home-assistant.io/redirect/oauth
   ```
4. In Home Assistant, go to **Settings → Devices & Services → Add Integration → Google Tasks**, enter your Client ID & Secret, and log in with **Account A**.
5. Click **Add Integration → Google Tasks** a second time, reuse the same Application Credentials, and log in with **Account B**.
6. Create a matching list (e.g. `"Shared"`) in Google Tasks on both accounts if you haven't already.

### 2. Create a Sync Group in Todo Sync
1. Go to **Settings → Devices & Services → Add Integration → Todo Sync**.
2. Enter a name (e.g., `Shared Tasks`).
3. Select the two (or more) `todo.*` lists to keep in sync (e.g., `todo.my_shared` and `todo.partner_shared`).
4. Choose your preferred settings:
   - **Sync interval:** `120` seconds (default) is a great balance for Google Tasks.
   - **Force refresh lists before syncing:** Keep **On** for Google Tasks / cloud lists.
   - **Sync permanent deletions:** Keep **On** if deleting an active task on one list should remove it from the others.
   - **Sync due dates / descriptions:** Toggle on or off as needed.

---

## Entities & Actions

Each Sync Group creates a service device in Home Assistant with:
- **`sensor.<group>_synced_tasks`**: Count of active synced tasks, plus attributes for `completed_tasks`, `total_tracked`, `synced_entities`, `last_sync_status`, `last_error`, and `last_changes`.
- **`sensor.<group>_last_sync`**: Timestamp of the last successful sync.
- **`button.<group>_sync_now`**: Immediately forces a refresh and sync.
- **Action `todo_sync.sync_now`**: Trigger a sync from automations or scripts (optionally scoped to a single `config_entry_id`).

---

## Limitations
- **Subtasks:** Home Assistant's `todo` platform only exposes flat tasks (`summary`, `status`, `due`, `description`), so Google Tasks subtasks are not exposed separately.
- **Due times on Google Tasks:** Google Tasks only stores due **dates** (no time-of-day). When syncing from a list with due datetimes to Google Tasks, Todo Sync automatically adapts the value to `YYYY-MM-DD`.
- **Conflict resolution:** Edits made to a task on one list always win via 3-way snapshot diffing. If the *same* task is renamed to two different titles on two lists within the exact same sync window, the first list in the group's entity order wins.

## License
MIT License — see [LICENSE](LICENSE).
