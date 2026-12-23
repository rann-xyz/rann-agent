"""Tests for the Database query helpers used by the CLI."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from rann_agent.storage.database import Database


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TestTaskHelpers:
    def test_get_list_and_delete_task(self):
        db = Database()
        conn = db._get_conn()
        user_id = f"user_{uuid.uuid4().hex[:8]}"
        conn.execute(
            "INSERT INTO users (id, email, password_hash, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, f"{user_id}@example.com", "x", _now(), _now()),
        )
        conn.execute(
            "INSERT INTO tasks (task_id, contract_json, state, created_at, updated_at, user_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("task_cli_1", '{"objective": "demo"}', "pending", _now(), _now(), user_id),
        )
        conn.commit()
        conn.close()

        task = db.get_task("task_cli_1")
        assert task is not None
        assert task["state"] == "pending"

        assert any(t["task_id"] == "task_cli_1" for t in db.list_tasks(limit=10))
        assert db.get_task("missing_task") is None

        assert db.delete_task("task_cli_1") is True
        assert db.get_task("task_cli_1") is None

    def test_incomplete_runs_and_transitions(self):
        db = Database()
        conn = db._get_conn()
        user_id = f"user_{uuid.uuid4().hex[:8]}"
        conn.execute(
            "INSERT INTO users (id, email, password_hash, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, f"{user_id}@example.com", "x", _now(), _now()),
        )
        conn.execute(
            "INSERT INTO tasks (task_id, contract_json, state, created_at, updated_at, user_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("task_run_1", "{}", "running", _now(), _now(), user_id),
        )
        conn.execute(
            "INSERT INTO runs (run_id, user_id, task_id, start_time) VALUES (?, ?, ?, ?)",
            ("run_cli_1", user_id, "task_run_1", _now()),
        )
        conn.execute(
            "INSERT INTO state_transitions (run_id, user_id, from_state, to_state, timestamp) "
            "VALUES (?, ?, ?, ?, ?)",
            ("run_cli_1", user_id, "CREATED", "EXECUTING", _now()),
        )
        conn.commit()
        conn.close()

        incomplete = db.get_incomplete_runs()
        assert any(r["run_id"] == "run_cli_1" for r in incomplete)

        transitions = db.get_transitions("run_cli_1")
        assert len(transitions) == 1
        assert transitions[0]["to_state"] == "EXECUTING"


class TestMemorySearch:
    def test_search_by_query_and_type(self):
        db = Database()
        conn = db._get_conn()
        conn.execute(
            "INSERT INTO memories (memory_id, memory_type, content, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("mem_cli_1", "semantic", "RANN stores data in SQLite", _now(), _now()),
        )
        conn.execute(
            "INSERT INTO memories (memory_id, memory_type, content, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("mem_cli_2", "episodic", "A run finished successfully", _now(), _now()),
        )
        conn.commit()
        conn.close()

        results = db.search_memories("SQLite")
        assert [r["memory_id"] for r in results] == ["mem_cli_1"]

        semantic = db.search_memories("", memory_type="semantic")
        assert all(r["memory_type"] == "semantic" for r in semantic)
        assert any(r["memory_id"] == "mem_cli_1" for r in semantic)

        assert db.search_memories("")  # empty query returns everything
