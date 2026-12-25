"""Use the production queue lease protocol with an isolated read-only shopping contract."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from threading import RLock
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from browserops_agent.execution import digest, encode
from browserops_demo.agent_queue import AgentQueueStore
from browserops_demo.market import MarketQuestion


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str = Field(pattern=r"^[0-9a-f]{32}$")
    binding: str = Field(min_length=1, max_length=128)
    request: MarketQuestion


class MarketQueue(AgentQueueStore):
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.worker = "market-" + uuid4().hex
        self._lock = RLock()
        path = self.root / "queue.sqlite"
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._init_agent_queue_schema()
        self._connection.execute(
            "CREATE TABLE IF NOT EXISTS market_progress("
            "id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)"
        )

    @staticmethod
    def _canonical_agent_task(task_id, task_json):
        item = Submission.model_validate_json(task_json)
        if item.uid != task_id:
            raise ValueError("mismatched task")
        return item.model_dump_json()

    def state_path(self, uid):
        return self.root / (uid + ".sqlite")

    def submit(self, uid, owner, request):
        payload = Submission(uid=uid, binding=owner[2], request=request)
        return self.create_agent_run(
            uid,
            uid,
            payload.model_dump_json(),
            "compatible",
            digest([owner, uid]),
            read_path="pages",
            submitted_by=owner[0],
            workspace_id=owner[1],
        )

    def visible(self, owner, uid=None):
        with self._lock:
            self.recover_expired_agent_runs()
            sql = (
                "SELECT r.*,p.snapshot FROM agent_runs r LEFT JOIN market_progress p "
                "ON r.id=p.id WHERE submitted_by=? AND workspace_id=?"
            )
            params = list(owner[:2])
            if uid is not None:
                sql += " AND r.id=?"
                params.append(uid)
            rows = self._connection.execute(sql + " ORDER BY r.rowid DESC", params)
            results = []
            for row in rows:
                task = Submission.model_validate_json(row["task_json"])
                if task.binding != owner[2] or task.uid != row["id"]:
                    continue
                snapshot = json.loads(row["snapshot"] or "{}")
                status = {"queued": "interrupted", "completed_unverified": "completed"}.get(
                    row["status"], row["status"]
                )
                if row["error_code"] in ("timeout", "review"):
                    status = row["error_code"]
                results.append(
                    dict(
                        id=row["id"],
                        status=status,
                        arm=task.request.arm,
                        question=task.request.question,
                        events=snapshot.get("events", []),
                        result=json.loads(row["result_json"] or "null"),
                        elapsed=snapshot.get("elapsed", 0),
                        attempts=row["attempt_count"],
                    )
                )
                if len(results) == 30:
                    break
            return results

    def claim(self, uid):
        row = self.claim_next_agent_run(uid, worker_id=self.worker, lease_seconds=30)
        return row["lease_token"] if row else None

    def save(self, uid, token, snapshot, *, release=False):
        with self._lock, self._connection:
            self._connection.execute("BEGIN IMMEDIATE")
            now = self._queue_now()
            row = self._agent_run(uid)
            if not self._owns_agent_run(row, self.worker, token, now):
                return False
            self._connection.execute(
                "INSERT OR REPLACE INTO market_progress VALUES (?,?)", (uid, encode(snapshot))
            )
            if release:
                self._connection.execute(
                    "UPDATE agent_runs SET lease_expires_at=? WHERE id=?", (now, uid)
                )
                self._recover_expired_agent_runs(now)
            return True

    def pulse(self, uid, token):
        row = self.heartbeat_agent_run(
            uid, worker_id=self.worker, lease_token=token, lease_seconds=30
        )
        return bool(row and row["cancel_requested_at"] is None)

    def finish(self, uid, token, status, result):
        state = {"completed": "completed_unverified", "cancelled": "cancelled"}.get(
            status, "failed"
        )
        return self.finish_agent_run(
            uid,
            state,
            encode(result) if status == "completed" else None,
            None if status == "completed" else status,
            worker_id=self.worker,
            lease_token=token,
        )

    def close(self):
        with self._lock:
            self._connection.close()
