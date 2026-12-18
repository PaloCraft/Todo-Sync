"""Unit tests for the pure-Python TodoSyncEngine."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest

# Load const.py and sync_engine.py directly without triggering __init__.py
# (which imports homeassistant).
_COMPONENT_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "todo_sync"
)


def _load_sync_modules():
    pkg_name = "todo_sync_testpkg"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(_COMPONENT_DIR)]
        sys.modules[pkg_name] = pkg

    const_spec = importlib.util.spec_from_file_location(
        f"{pkg_name}.const", _COMPONENT_DIR / "const.py"
    )
    assert const_spec and const_spec.loader
    const_mod = importlib.util.module_from_spec(const_spec)
    sys.modules[f"{pkg_name}.const"] = const_mod
    const_spec.loader.exec_module(const_mod)

    eng_spec = importlib.util.spec_from_file_location(
        f"{pkg_name}.sync_engine", _COMPONENT_DIR / "sync_engine.py"
    )
    assert eng_spec and eng_spec.loader
    eng_mod = importlib.util.module_from_spec(eng_spec)
    sys.modules[f"{pkg_name}.sync_engine"] = eng_mod
    eng_spec.loader.exec_module(eng_mod)
    return const_mod, eng_mod


const, engine_mod = _load_sync_modules()
EntityCapabilities = engine_mod.EntityCapabilities
SyncOptions = engine_mod.SyncOptions
SyncState = engine_mod.SyncState
TodoItemData = engine_mod.TodoItemData
TodoSyncEngine = engine_mod.TodoSyncEngine
STATUS_NEEDS_ACTION = const.STATUS_NEEDS_ACTION
STATUS_COMPLETED = const.STATUS_COMPLETED


class FakeTodoBackend:
    """In-memory fake todo backend mimicking Home Assistant todo entities."""

    def __init__(
        self,
        capabilities: dict[str, EntityCapabilities] | None = None,
    ) -> None:
        self.lists: dict[str, dict[str, TodoItemData]] = {}
        self.capabilities: dict[str, EntityCapabilities] = capabilities or {}
        self._uid_counter = 0
        self.fail_entities: set[str] = set()
        self.delay_visibility_once: set[str] = set()
        self._delayed_items: dict[str, list[TodoItemData]] = {}
        self.call_log: list[tuple[str, str, str]] = []

    def _next_uid(self, entity_id: str) -> str:
        self._uid_counter += 1
        prefix = entity_id.split(".")[-1]
        return f"{prefix}_uid_{self._uid_counter}"

    def seed_item(
        self,
        entity_id: str,
        summary: str,
        *,
        status: str = STATUS_NEEDS_ACTION,
        due: str | None = None,
        description: str | None = None,
        uid: str | None = None,
    ) -> str:
        """Directly insert an item simulating an external app/voice change."""
        self.lists.setdefault(entity_id, {})
        item_uid = uid or self._next_uid(entity_id)
        self.lists[entity_id][item_uid] = TodoItemData(
            uid=item_uid,
            summary=summary,
            status=status,
            due=due,
            description=description,
        )
        return item_uid

    def external_update(
        self,
        entity_id: str,
        uid: str,
        *,
        summary: str | None = None,
        status: str | None = None,
        due: str | None = ...,  # type: ignore[assignment]
        description: str | None = ...,  # type: ignore[assignment]
    ) -> None:
        """Modify an item externally (e.g. via phone or Gemini)."""
        cur = self.lists[entity_id][uid]
        self.lists[entity_id][uid] = TodoItemData(
            uid=cur.uid,
            summary=cur.summary if summary is None else summary,
            status=cur.status if status is None else status,
            due=cur.due if due is ... else due,
            description=cur.description if description is ... else description,
        )

    def external_delete(self, entity_id: str, uid: str) -> None:
        """Delete an item externally."""
        self.lists[entity_id].pop(uid, None)

    async def get_capabilities(self, entity_id: str) -> EntityCapabilities:
        return self.capabilities.get(entity_id, EntityCapabilities())

    async def get_items(self, entity_id: str) -> list[TodoItemData]:
        if entity_id in self.fail_entities:
            raise RuntimeError(f"Simulated outage for {entity_id}")
        # Flush any delayed items on the *second* get_items after delay was cleared.
        if entity_id not in self.delay_visibility_once and entity_id in self._delayed_items:
            for item in self._delayed_items.pop(entity_id):
                self.lists.setdefault(entity_id, {})[item.uid] = item
        return list(self.lists.get(entity_id, {}).values())

    async def add_item(
        self,
        entity_id: str,
        summary: str,
        due: str | None = None,
        description: str | None = None,
    ) -> None:
        self.call_log.append(("add", entity_id, summary))
        item = TodoItemData(
            uid=self._next_uid(entity_id),
            summary=summary,
            status=STATUS_NEEDS_ACTION,
            due=due,
            description=description,
        )
        if entity_id in self.delay_visibility_once:
            self._delayed_items.setdefault(entity_id, []).append(item)
            return
        self.lists.setdefault(entity_id, {})[item.uid] = item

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
        self.call_log.append(("update", entity_id, uid))
        cur = self.lists[entity_id][uid]
        self.lists[entity_id][uid] = TodoItemData(
            uid=cur.uid,
            summary=rename if rename is not None else cur.summary,
            status=status if status is not None else cur.status,
            due=due if set_due else cur.due,
            description=(description or None) if set_description else cur.description,
        )

    async def remove_item(self, entity_id: str, uid: str) -> None:
        self.call_log.append(("remove", entity_id, uid))
        self.lists[entity_id].pop(uid, None)


class TestTodoSyncEngine(unittest.IsolatedAsyncioTestCase):
    """Comprehensive tests for two-way and N-way todo synchronization."""

    def setUp(self) -> None:
        self.alice = "todo.alice_shared"
        self.bob = "todo.bob_shared"
        self.charlie = "todo.charlie_shared"

    async def test_bidirectional_add_and_idempotency(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        backend.seed_item(self.alice, "Buy milk")
        backend.seed_item(self.bob, "Walk dog")

        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        stats = await engine.sync()

        self.assertEqual(stats.created, 2)
        self.assertEqual(stats.active_tasks, 2)
        alice_summaries = {i.summary for i in backend.lists[self.alice].values()}
        bob_summaries = {i.summary for i in backend.lists[self.bob].values()}
        self.assertEqual(alice_summaries, {"Buy milk", "Walk dog"})
        self.assertEqual(bob_summaries, {"Buy milk", "Walk dog"})

        # Second sync with no external changes must perform zero writes.
        backend.call_log.clear()
        stats2 = await engine.sync()
        self.assertEqual(backend.call_log, [])
        self.assertEqual(stats2.created, 0)
        self.assertEqual(stats2.updated, 0)
        self.assertEqual(stats2.completed, 0)

    async def test_check_off_marks_completed_on_both_lists(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        uid_a = backend.seed_item(self.alice, "Pay electricity bill")

        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        bob_items = list(backend.lists[self.bob].values())
        self.assertEqual(len(bob_items), 1)
        uid_b = bob_items[0].uid

        # Partner checks it off on Bob's list.
        backend.external_update(self.bob, uid_b, status=STATUS_COMPLETED)
        stats = await engine.sync()

        self.assertEqual(stats.completed, 1)
        self.assertEqual(backend.lists[self.alice][uid_a].status, STATUS_COMPLETED)
        self.assertEqual(backend.lists[self.bob][uid_b].status, STATUS_COMPLETED)
        self.assertEqual(stats.active_tasks, 0)
        self.assertEqual(stats.completed_tasks, 1)

        # Follow-up sync does nothing.
        backend.call_log.clear()
        await engine.sync()
        self.assertEqual(backend.call_log, [])

    async def test_reopen_completed_task(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        uid_a = backend.seed_item(self.alice, "Take vitamins")
        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        uid_b = next(iter(backend.lists[self.bob]))
        backend.external_update(self.alice, uid_a, status=STATUS_COMPLETED)
        await engine.sync()
        self.assertEqual(backend.lists[self.bob][uid_b].status, STATUS_COMPLETED)

        # Bob unchecks the task.
        backend.external_update(self.bob, uid_b, status=STATUS_NEEDS_ACTION)
        stats = await engine.sync()
        self.assertEqual(stats.reopened, 1)
        self.assertEqual(backend.lists[self.alice][uid_a].status, STATUS_NEEDS_ACTION)

    async def test_initial_pairing_prevents_duplicates_and_ignores_old_completed(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        # Both accounts already have "Buy milk" (different case/spacing).
        backend.seed_item(self.alice, "Buy milk", due="2026-12-24")
        backend.seed_item(self.bob, "  buy   Milk ")
        # Old completed history on Alice's account should NOT be synced.
        backend.seed_item(self.alice, "Old 2024 task", status=STATUS_COMPLETED)

        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        stats = await engine.sync()

        self.assertEqual(stats.created, 0)
        self.assertEqual(stats.paired_existing, 1)
        self.assertEqual(len(backend.lists[self.bob]), 1)
        # Due date from Alice was backfilled to Bob's paired item.
        bob_item = next(iter(backend.lists[self.bob].values()))
        self.assertEqual(bob_item.due, "2026-12-24")
        # Old completed item was not added to Bob.
        self.assertNotIn(
            "Old 2024 task",
            {i.summary for i in backend.lists[self.bob].values()},
        )

    async def test_rename_and_duplicate_titles_tracked_by_uid(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        uid_a1 = backend.seed_item(self.alice, "Call mom")
        uid_a2 = backend.seed_item(self.alice, "Call mom")

        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()
        self.assertEqual(len(backend.lists[self.bob]), 2)

        # Rename first copy and check off second copy on Alice.
        backend.external_update(self.alice, uid_a1, summary="Call mom about dinner")
        backend.external_update(self.alice, uid_a2, status=STATUS_COMPLETED)
        await engine.sync()

        bob_items = list(backend.lists[self.bob].values())
        summaries_and_statuses = sorted((i.summary, i.status) for i in bob_items)
        self.assertEqual(
            summaries_and_statuses,
            [
                ("Call mom", STATUS_COMPLETED),
                ("Call mom about dinner", STATUS_NEEDS_ACTION),
            ],
        )

    async def test_due_datetime_to_date_only_entity_no_loop(self) -> None:
        backend = FakeTodoBackend(
            capabilities={
                self.alice: EntityCapabilities(
                    supports_due_date=True,
                    supports_due_datetime=True,
                    supports_description=True,
                ),
                self.bob: EntityCapabilities(
                    supports_due_date=True,
                    supports_due_datetime=False,  # Like Google Tasks
                    supports_description=True,
                ),
            }
        )
        state = SyncState()
        backend.seed_item(
            self.alice,
            "Doctor appointment",
            due="2026-12-28T15:30:00",
            description="Bring Medicare card",
        )

        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        bob_item = next(iter(backend.lists[self.bob].values()))
        self.assertEqual(bob_item.due, "2026-12-28")
        self.assertEqual(bob_item.description, "Bring Medicare card")

        # Next sync must NOT overwrite Alice's datetime or ping-pong Bob's date.
        backend.call_log.clear()
        await engine.sync()
        self.assertEqual(backend.call_log, [])

    async def test_sync_deletions_enabled_and_disabled(self) -> None:
        # Case 1: sync_deletions=True
        backend = FakeTodoBackend()
        state = SyncState()
        uid_a = backend.seed_item(self.alice, "Cancel subscription")
        engine = TodoSyncEngine(
            backend,
            [self.alice, self.bob],
            state,
            options=SyncOptions(sync_deletions=True),
        )
        await engine.sync()
        self.assertEqual(len(backend.lists[self.bob]), 1)

        backend.external_delete(self.alice, uid_a)
        stats = await engine.sync()
        self.assertEqual(stats.deleted, 1)
        self.assertEqual(len(backend.lists[self.bob]), 0)
        self.assertEqual(len(state.records), 0)

        # Case 2: sync_deletions=False -> deletion on Alice does not delete Bob or resurrect Alice
        backend2 = FakeTodoBackend()
        state2 = SyncState()
        uid_a2 = backend2.seed_item(self.alice, "Optional chore")
        engine2 = TodoSyncEngine(
            backend2,
            [self.alice, self.bob],
            state2,
            options=SyncOptions(sync_deletions=False),
        )
        await engine2.sync()
        backend2.external_delete(self.alice, uid_a2)
        stats2 = await engine2.sync()
        self.assertEqual(stats2.deleted, 0)
        self.assertEqual(len(backend2.lists[self.bob]), 1)
        self.assertEqual(len(backend2.lists[self.alice]), 0)

    async def test_clearing_completed_tasks_never_resurrects_them(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        uid_a = backend.seed_item(self.alice, "Wash car")
        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        backend.external_update(self.alice, uid_a, status=STATUS_COMPLETED)
        await engine.sync()

        # Alice clicks "Delete all completed tasks" in Google Tasks.
        backend.external_delete(self.alice, uid_a)
        backend.call_log.clear()
        await engine.sync()

        # Must not re-add to Alice and must not delete from Bob.
        self.assertEqual(backend.call_log, [])
        self.assertEqual(len(backend.lists[self.alice]), 0)
        self.assertEqual(len(backend.lists[self.bob]), 1)

    async def test_three_way_sync(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        backend.seed_item(self.alice, "Plan holiday")

        engine = TodoSyncEngine(
            backend, [self.alice, self.bob, self.charlie], state
        )
        stats = await engine.sync()
        self.assertEqual(stats.created, 2)
        self.assertEqual(len(backend.lists[self.bob]), 1)
        self.assertEqual(len(backend.lists[self.charlie]), 1)

        # Charlie checks it off -> Alice & Bob both marked completed.
        uid_c = next(iter(backend.lists[self.charlie]))
        backend.external_update(self.charlie, uid_c, status=STATUS_COMPLETED)
        stats2 = await engine.sync()
        self.assertEqual(stats2.completed, 2)
        for ent in (self.alice, self.bob, self.charlie):
            item = next(iter(backend.lists[ent].values()))
            self.assertEqual(item.status, STATUS_COMPLETED)

    async def test_outage_aborts_safely_without_mutations(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        backend.seed_item(self.alice, "Important task")
        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        backend.fail_entities.add(self.bob)
        backend.call_log.clear()
        with self.assertRaises(RuntimeError):
            await engine.sync()

        self.assertEqual(backend.call_log, [])
        self.assertEqual(len(backend.lists[self.alice]), 1)
        self.assertEqual(len(state.records), 1)

    async def test_state_serialization_round_trip(self) -> None:
        backend = FakeTodoBackend()
        state = SyncState()
        backend.seed_item(
            self.alice,
            "Book flights",
            due="2026-12-30",
            description="Window seat",
        )
        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        serialized = json.dumps(state.to_dict())
        restored = SyncState.from_dict(json.loads(serialized))

        backend.call_log.clear()
        engine_after_restart = TodoSyncEngine(
            backend, [self.alice, self.bob], restored
        )
        await engine_after_restart.sync()
        self.assertEqual(backend.call_log, [])

    async def test_eventual_consistency_uid_recovery_no_duplicate(self) -> None:
        backend = FakeTodoBackend()
        backend.delay_visibility_once.add(self.bob)
        state = SyncState()
        backend.seed_item(self.alice, "Buy coffee")

        engine = TodoSyncEngine(backend, [self.alice, self.bob], state)
        await engine.sync()

        # First cycle added to Bob, but Bob didn't return it yet.
        rec = next(iter(state.records.values()))
        self.assertNotIn(self.bob, rec.uids)

        # Next cycle Bob now surfaces the item; engine must recover UID cleanly
        # without issuing another add_item.
        backend.delay_visibility_once.clear()
        backend.call_log.clear()
        stats2 = await engine.sync()
        self.assertEqual(stats2.created, 0)
        self.assertEqual(stats2.paired_existing, 1)
        self.assertIn(self.bob, rec.uids)
        self.assertEqual(len(backend.lists[self.bob]), 1)


if __name__ == "__main__":
    unittest.main()
