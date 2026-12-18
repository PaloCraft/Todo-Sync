"""Pure-Python N-way UID-based sync engine for Home Assistant todo lists.

This module intentionally has zero Home Assistant imports so the reconciliation
logic can be exhaustively unit-tested in isolation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from typing import Any, Protocol
import uuid

from .const import STATUS_COMPLETED, STATUS_NEEDS_ACTION

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntityCapabilities:
    """Capabilities supported by a target todo entity."""

    supports_create: bool = True
    supports_delete: bool = True
    supports_update: bool = True
    supports_due_date: bool = True
    supports_due_datetime: bool = False
    supports_description: bool = True


@dataclass(frozen=True)
class TodoItemData:
    """Normalised representation of a single todo item returned by todo.get_items."""

    uid: str
    summary: str
    status: str  # "needs_action" | "completed"
    due: str | None = None
    description: str | None = None

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> TodoItemData:
        """Create from a Home Assistant todo.get_items dict."""
        due_val = raw.get("due")
        if due_val is not None:
            due_val = str(due_val).strip() or None
        desc_val = raw.get("description")
        if desc_val is not None:
            desc_val = str(desc_val)
            if desc_val == "":
                desc_val = None
        return cls(
            uid=str(raw["uid"]),
            summary=str(raw.get("summary", "")).strip(),
            status=str(raw.get("status", STATUS_NEEDS_ACTION)),
            due=due_val,
            description=desc_val,
        )


@dataclass
class TaskSnapshot:
    """Last canonical agreed-upon state of a synced task."""

    summary: str
    status: str = STATUS_NEEDS_ACTION
    due: str | None = None
    description: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise snapshot to JSON-compatible dict."""
        return {
            "summary": self.summary,
            "status": self.status,
            "due": self.due,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskSnapshot:
        """Deserialise snapshot from dict."""
        return cls(
            summary=str(data.get("summary", "")),
            status=str(data.get("status", STATUS_NEEDS_ACTION)),
            due=data.get("due"),
            description=data.get("description"),
        )


@dataclass
class SyncRecord:
    """Persistent mapping linking one logical task across multiple todo entities."""

    sync_id: str
    uids: dict[str, str] = field(default_factory=dict)  # entity_id -> platform uid
    snapshot: TaskSnapshot = field(default_factory=lambda: TaskSnapshot(summary=""))

    def to_dict(self) -> dict[str, Any]:
        """Serialise record to JSON-compatible dict."""
        return {
            "sync_id": self.sync_id,
            "uids": dict(self.uids),
            "snapshot": self.snapshot.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SyncRecord:
        """Deserialise record from dict."""
        return cls(
            sync_id=str(data["sync_id"]),
            uids={str(k): str(v) for k, v in data.get("uids", {}).items()},
            snapshot=TaskSnapshot.from_dict(data.get("snapshot", {})),
        )


@dataclass
class SyncState:
    """Persistent sync state saved in Home Assistant .storage."""

    records: dict[str, SyncRecord] = field(default_factory=dict)  # sync_id -> SyncRecord
    last_sync: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise full sync state."""
        return {
            "records": {
                sid: rec.to_dict() for sid, rec in self.records.items()
            },
            "last_sync": self.last_sync,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SyncState:
        """Deserialise full sync state."""
        if not data:
            return cls()
        raw_records = data.get("records", {})
        records = {
            str(sid): SyncRecord.from_dict(rec)
            for sid, rec in raw_records.items()
        }
        return cls(records=records, last_sync=data.get("last_sync"))


@dataclass
class SyncOptions:
    """Behaviour configuration for a sync group."""

    sync_deletions: bool = True
    sync_due_date: bool = True
    sync_description: bool = True


@dataclass
class SyncStats:
    """Summary of actions performed during a single sync cycle."""

    created: int = 0
    completed: int = 0
    reopened: int = 0
    updated: int = 0
    deleted: int = 0
    paired_existing: int = 0
    active_tasks: int = 0
    completed_tasks: int = 0
    total_tracked: int = 0

    def to_dict(self) -> dict[str, int]:
        """Convert stats to a plain dictionary."""
        return {
            "created": self.created,
            "completed": self.completed,
            "reopened": self.reopened,
            "updated": self.updated,
            "deleted": self.deleted,
            "paired_existing": self.paired_existing,
        }


class TodoBackend(Protocol):
    """Abstract interface for interacting with todo entities."""

    async def get_capabilities(self, entity_id: str) -> EntityCapabilities:
        """Return supported feature flags for an entity."""

    async def get_items(self, entity_id: str) -> list[TodoItemData]:
        """Fetch all items (needs_action and completed) from an entity."""

    async def add_item(
        self,
        entity_id: str,
        summary: str,
        due: str | None = None,
        description: str | None = None,
    ) -> None:
        """Create a new item on the target entity."""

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
        """Update an existing item by UID on the target entity."""

    async def remove_item(self, entity_id: str, uid: str) -> None:
        """Delete an item by UID from the target entity."""


def _normalize_summary(summary: str) -> str:
    """Case-insensitive normalised summary for initial/fallback matching."""
    return " ".join(summary.strip().lower().split())


def _normalize_due(due: str | None, *, date_only: bool = False) -> str | None:
    """Normalise a due date/datetime string for comparison."""
    if not due:
        return None
    val = due.strip()
    if not val:
        return None
    if date_only and len(val) >= 10:
        return val[:10]
    return val


def _due_for_entity(due: str | None, caps: EntityCapabilities) -> str | None:
    """Adapt a due value to what the target entity supports."""
    if not due:
        return None
    if caps.supports_due_datetime:
        return due
    if caps.supports_due_date:
        return due[:10] if len(due) >= 10 else due
    return None


def _due_matches(
    item_due: str | None,
    canonical_due: str | None,
    caps: EntityCapabilities,
) -> bool:
    """Check whether an entity's due value already matches canonical due."""
    if not (caps.supports_due_date or caps.supports_due_datetime):
        return True
    date_only = not caps.supports_due_datetime
    return _normalize_due(item_due, date_only=date_only) == _normalize_due(
        canonical_due, date_only=date_only
    )


def _desc_matches(
    item_desc: str | None,
    canonical_desc: str | None,
    caps: EntityCapabilities,
) -> bool:
    """Check whether an entity's description already matches canonical description."""
    if not caps.supports_description:
        return True
    return (item_desc or "").strip() == (canonical_desc or "").strip()


class TodoSyncEngine:
    """Coordinates N-way synchronisation across multiple todo entities."""

    def __init__(
        self,
        backend: TodoBackend,
        entities: list[str],
        state: SyncState,
        options: SyncOptions | None = None,
    ) -> None:
        """Initialise the sync engine."""
        self.backend = backend
        self.entities = list(entities)
        self.state = state
        self.options = options or SyncOptions()

    async def sync(self) -> SyncStats:
        """Run one complete N-way sync cycle and mutate `self.state` in place."""
        stats = SyncStats()
        if len(self.entities) < 2:
            return stats

        # 1. Fetch capabilities and all items from every participating entity.
        # If any entity fails, raise so the coordinator aborts safely without
        # mistaking an outage for mass deletions.
        capabilities: dict[str, EntityCapabilities] = {}
        current_by_entity: dict[str, dict[str, TodoItemData]] = {}
        for entity_id in self.entities:
            capabilities[entity_id] = await self.backend.get_capabilities(entity_id)
            items = await self.backend.get_items(entity_id)
            current_by_entity[entity_id] = {item.uid: item for item in items}

        # Track which UIDs on each entity are already accounted for by a SyncRecord.
        matched_uids: dict[str, set[str]] = {e: set() for e in self.entities}
        for record in self.state.records.values():
            for entity_id, uid in list(record.uids.items()):
                if entity_id in current_by_entity and uid in current_by_entity[entity_id]:
                    matched_uids[entity_id].add(uid)

        # Recover missing UIDs on existing active records (e.g., if a newly added
        # entity already contains a matching task, or if a prior add_item's UID
        # wasn't visible yet due to cloud eventual consistency).
        for record in self.state.records.values():
            if record.snapshot.status != STATUS_NEEDS_ACTION:
                continue
            target_norm = _normalize_summary(record.snapshot.summary)
            for entity_id in self.entities:
                if entity_id in record.uids:
                    continue
                for uid, item in current_by_entity[entity_id].items():
                    if uid in matched_uids[entity_id]:
                        continue
                    if (
                        item.status == STATUS_NEEDS_ACTION
                        and _normalize_summary(item.summary) == target_norm
                    ):
                        record.uids[entity_id] = uid
                        matched_uids[entity_id].add(uid)
                        stats.paired_existing += 1
                        break

        # 2. Reconcile existing tracked SyncRecords.
        records_to_remove: list[str] = []
        pending_creations: dict[str, list[SyncRecord]] = {e: [] for e in self.entities}

        for sync_id, record in list(self.state.records.items()):
            # Prune references to entities that were removed from config.
            for entity_id in list(record.uids.keys()):
                if entity_id not in current_by_entity:
                    del record.uids[entity_id]

            present_items: dict[str, TodoItemData] = {}
            missing_known_entities: list[str] = []

            for entity_id in self.entities:
                uid = record.uids.get(entity_id)
                if uid is not None:
                    if uid in current_by_entity[entity_id]:
                        present_items[entity_id] = current_by_entity[entity_id][uid]
                    else:
                        missing_known_entities.append(entity_id)

            # If the task is gone from ALL participating lists, prune the record.
            if not present_items:
                records_to_remove.append(sync_id)
                continue

            # Handle disappearance from an entity that previously held this task.
            if missing_known_entities:
                if record.snapshot.status == STATUS_COMPLETED:
                    # Completed tasks are frequently archived/cleared by users or
                    # Google Tasks; never resurrect them. Just drop missing refs.
                    for entity_id in missing_known_entities:
                        record.uids.pop(entity_id, None)
                else:
                    # Active task disappeared completely from at least one list.
                    if self.options.sync_deletions:
                        for entity_id, item in present_items.items():
                            if capabilities[entity_id].supports_delete:
                                await self.backend.remove_item(entity_id, item.uid)
                                stats.deleted += 1
                        records_to_remove.append(sync_id)
                        continue
                    # Deletions not synced: stop tracking so we don't resurrect it.
                    records_to_remove.append(sync_id)
                    continue

            # Compute canonical target state via 3-way diff against snapshot.
            target_status = self._resolve_status(record, present_items)
            target_summary = self._resolve_summary(record, present_items)
            target_due = self._resolve_due(record, present_items, capabilities)
            target_desc = self._resolve_description(record, present_items, capabilities)

            # Propagate changes to every present entity that differs.
            for entity_id, item in present_items.items():
                caps = capabilities[entity_id]
                if not caps.supports_update:
                    continue

                rename_arg: str | None = None
                status_arg: str | None = None
                due_arg: str | None = None
                set_due = False
                desc_arg: str | None = None
                set_desc = False

                if item.summary != target_summary:
                    rename_arg = target_summary

                if item.status != target_status:
                    status_arg = target_status

                if self.options.sync_due_date and not _due_matches(
                    item.due, target_due, caps
                ):
                    due_arg = _due_for_entity(target_due, caps)
                    set_due = True

                if self.options.sync_description and not _desc_matches(
                    item.description, target_desc, caps
                ):
                    desc_arg = target_desc
                    set_desc = True

                if (
                    rename_arg is not None
                    or status_arg is not None
                    or set_due
                    or set_desc
                ):
                    await self.backend.update_item(
                        entity_id,
                        item.uid,
                        rename=rename_arg,
                        status=status_arg,
                        due=due_arg,
                        set_due=set_due,
                        description=desc_arg,
                        set_description=set_desc,
                    )
                    if status_arg == STATUS_COMPLETED:
                        stats.completed += 1
                    elif status_arg == STATUS_NEEDS_ACTION:
                        stats.reopened += 1
                    else:
                        stats.updated += 1

            # Update canonical snapshot.
            record.snapshot = TaskSnapshot(
                summary=target_summary,
                status=target_status,
                due=target_due,
                description=target_desc,
            )

            # If an entity was newly added to the config (never had a UID for this
            # record) and the task is still active, schedule creation on it.
            if target_status == STATUS_NEEDS_ACTION:
                for entity_id in self.entities:
                    if entity_id not in record.uids:
                        pending_creations[entity_id].append(record)

        for sync_id in records_to_remove:
            self.state.records.pop(sync_id, None)

        # 3. Discover brand-new unmatched active items across all entities.
        # Unmatched items that are ALREADY completed are intentionally ignored so
        # historical completed items are never copied to another account.
        unmatched_active: dict[str, list[TodoItemData]] = {}
        for entity_id in self.entities:
            unmatched_active[entity_id] = [
                item
                for uid, item in current_by_entity[entity_id].items()
                if uid not in matched_uids[entity_id]
                and item.status == STATUS_NEEDS_ACTION
                and item.summary != ""
            ]

        # Group unmatched active items with identical normalised summaries across
        # different entities so initial sync (or simultaneous voice adds) pairs
        # them cleanly instead of creating duplicates.
        new_records: list[SyncRecord] = []
        consumed_unmatched: dict[str, set[str]] = {e: set() for e in self.entities}

        for entity_id in self.entities:
            for item in unmatched_active[entity_id]:
                if item.uid in consumed_unmatched[entity_id]:
                    continue

                consumed_unmatched[entity_id].add(item.uid)
                norm = _normalize_summary(item.summary)

                uids_map: dict[str, str] = {entity_id: item.uid}
                chosen_due = item.due
                chosen_desc = item.description

                # Look for an existing unmatched active item with the same title
                # on any other entity.
                for other_entity in self.entities:
                    if other_entity == entity_id:
                        continue
                    for other_item in unmatched_active[other_entity]:
                        if other_item.uid in consumed_unmatched[other_entity]:
                            continue
                        if _normalize_summary(other_item.summary) == norm:
                            consumed_unmatched[other_entity].add(other_item.uid)
                            uids_map[other_entity] = other_item.uid
                            stats.paired_existing += 1
                            if chosen_due is None and other_item.due is not None:
                                chosen_due = other_item.due
                            if chosen_desc is None and other_item.description is not None:
                                chosen_desc = other_item.description
                            break

                new_rec = SyncRecord(
                    sync_id=uuid.uuid4().hex,
                    uids=uids_map,
                    snapshot=TaskSnapshot(
                        summary=item.summary,
                        status=STATUS_NEEDS_ACTION,
                        due=chosen_due,
                        description=chosen_desc,
                    ),
                )
                self.state.records[new_rec.sync_id] = new_rec
                new_records.append(new_rec)

                # If paired items had differing metadata (e.g., one had a due date),
                # backfill it onto the paired item that lacks it.
                for paired_entity, paired_uid in uids_map.items():
                    paired_item = current_by_entity[paired_entity][paired_uid]
                    caps = capabilities[paired_entity]
                    if not caps.supports_update:
                        continue
                    set_due = (
                        self.options.sync_due_date
                        and chosen_due is not None
                        and not _due_matches(paired_item.due, chosen_due, caps)
                    )
                    set_desc = (
                        self.options.sync_description
                        and chosen_desc is not None
                        and not _desc_matches(paired_item.description, chosen_desc, caps)
                    )
                    if set_due or set_desc:
                        await self.backend.update_item(
                            paired_entity,
                            paired_uid,
                            due=_due_for_entity(chosen_due, caps) if set_due else None,
                            set_due=set_due,
                            description=chosen_desc if set_desc else None,
                            set_description=set_desc,
                        )
                        stats.updated += 1

                # Queue creation on entities that don't have this task yet.
                for target_entity in self.entities:
                    if target_entity not in uids_map:
                        pending_creations[target_entity].append(new_rec)

        # 4. Execute pending creations per target entity and discover their new UIDs.
        for target_entity, recs_to_create in pending_creations.items():
            if not recs_to_create:
                continue
            caps = capabilities[target_entity]
            if not caps.supports_create:
                continue

            before_uids = set(current_by_entity[target_entity].keys())
            created_records: list[SyncRecord] = []

            for rec in recs_to_create:
                due_arg = (
                    _due_for_entity(rec.snapshot.due, caps)
                    if self.options.sync_due_date
                    else None
                )
                desc_arg = (
                    rec.snapshot.description
                    if (self.options.sync_description and caps.supports_description)
                    else None
                )
                await self.backend.add_item(
                    target_entity,
                    summary=rec.snapshot.summary,
                    due=due_arg,
                    description=desc_arg,
                )
                created_records.append(rec)
                stats.created += 1

            # Re-fetch the target entity once to map each created task to its new UID.
            after_items = await self.backend.get_items(target_entity)
            new_items = [item for item in after_items if item.uid not in before_uids]
            claimed_new_uids: set[str] = set()

            for rec in created_records:
                target_norm = _normalize_summary(rec.snapshot.summary)
                found_uid: str | None = None
                for candidate in new_items:
                    if candidate.uid in claimed_new_uids:
                        continue
                    if _normalize_summary(candidate.summary) == target_norm:
                        found_uid = candidate.uid
                        claimed_new_uids.add(candidate.uid)
                        break

                if found_uid is not None:
                    rec.uids[target_entity] = found_uid
                else:
                    _LOGGER.warning(
                        "Created task '%s' on %s but could not immediately discover its UID; "
                        "it will pair on the next sync cycle",
                        rec.snapshot.summary,
                        target_entity,
                    )

        # 5. Finalize metadata and stats.
        self.state.last_sync = datetime.now(timezone.utc).isoformat()
        stats.total_tracked = len(self.state.records)
        stats.active_tasks = sum(
            1
            for rec in self.state.records.values()
            if rec.snapshot.status == STATUS_NEEDS_ACTION
        )
        stats.completed_tasks = stats.total_tracked - stats.active_tasks
        return stats

    def _resolve_status(
        self,
        record: SyncRecord,
        present_items: dict[str, TodoItemData],
    ) -> str:
        """Resolve canonical status.

        - If the task was active and ANY list marked it completed -> completed.
        - If the task was completed and ANY list reopened it -> needs_action.
        """
        prev = record.snapshot.status
        if prev == STATUS_NEEDS_ACTION:
            for item in present_items.values():
                if item.status == STATUS_COMPLETED:
                    return STATUS_COMPLETED
            return STATUS_NEEDS_ACTION

        # Previously completed: reopen only if an entity explicitly changed back.
        for item in present_items.values():
            if item.status == STATUS_NEEDS_ACTION:
                return STATUS_NEEDS_ACTION
        return STATUS_COMPLETED

    def _resolve_summary(
        self,
        record: SyncRecord,
        present_items: dict[str, TodoItemData],
    ) -> str:
        """Resolve canonical summary using 3-way diff against snapshot."""
        prev = record.snapshot.summary
        for entity_id in self.entities:
            item = present_items.get(entity_id)
            if item is not None and item.summary != prev and item.summary != "":
                return item.summary
        return prev

    def _resolve_due(
        self,
        record: SyncRecord,
        present_items: dict[str, TodoItemData],
        capabilities: dict[str, EntityCapabilities],
    ) -> str | None:
        """Resolve canonical due date using 3-way diff against snapshot."""
        prev = record.snapshot.due
        if not self.options.sync_due_date:
            return prev

        for entity_id in self.entities:
            item = present_items.get(entity_id)
            if item is None:
                continue
            caps = capabilities[entity_id]
            if not (caps.supports_due_date or caps.supports_due_datetime):
                continue
            if not _due_matches(item.due, prev, caps):
                return item.due
        return prev

    def _resolve_description(
        self,
        record: SyncRecord,
        present_items: dict[str, TodoItemData],
        capabilities: dict[str, EntityCapabilities],
    ) -> str | None:
        """Resolve canonical description using 3-way diff against snapshot."""
        prev = record.snapshot.description
        if not self.options.sync_description:
            return prev

        for entity_id in self.entities:
            item = present_items.get(entity_id)
            if item is None:
                continue
            caps = capabilities[entity_id]
            if not caps.supports_description:
                continue
            if not _desc_matches(item.description, prev, caps):
                return item.description
        return prev
