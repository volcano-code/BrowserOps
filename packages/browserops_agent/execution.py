"""One policy lifecycle for interactive and graded shopping agents.

Recovery reopens a clean browser. Reuse a model decision only after the same
read path, observations and request have been reconstructed. Never repeat
a submission whose outcome is uncertain.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class RecoveryError(RuntimeError):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Checkpoint:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.cursor = 0

    @property
    def state(self):
        return self.db.execute("SELECT phase FROM task WHERE id=1").fetchone()[0]

    def lookup(self, key):
        if self.state != "reading":
            raise RecoveryError("not reading")
        saved = self.db.execute(
            "SELECT stamp, payload FROM decision WHERE seq=?", (self.cursor,)
        ).fetchone()
        if saved is None:
            return None
        if saved[0] != key:
            raise RecoveryError("observations or request changed")
        self.cursor += 1
        return json.loads(saved[1])

    def append(self, key, turns):
        with self.db:
            self.db.execute("INSERT INTO decision VALUES(?,?,?)", (self.cursor, key, encode(turns)))
        self.cursor += 1

    def barrier(self, urls):
        with self.db:
            if self.cursor != self.db.execute("SELECT count(*) FROM decision").fetchone()[0]:
                raise RecoveryError("unconsumed checkpoints")
            changed = self.db.execute(
                "UPDATE task SET phase='submitting',sent=? WHERE id=1 AND phase='reading'",
                (encode(urls),),
            )
            if not changed.rowcount:
                raise RecoveryError("duplicate submission")

    def finish(self, row):
        with self.db:
            sent = self.db.execute("SELECT sent FROM task WHERE phase='submitting'").fetchone()
            if (
                not sent
                or row["host"]["submitted"] != ("###".join(json.loads(sent[0])) or "Done")
                or not row["host"]["done"]
            ):
                raise RecoveryError("unconfirmed submission")
            self.db.execute(
                "UPDATE task SET phase='completed', result=? WHERE id=1", (encode(row),)
            )

    def result(self):
        if self.state == "submitting":
            raise RecoveryError("unknown submission outcome, manual review required")
        if self.state == "completed":
            return json.loads(self.db.execute("SELECT result FROM task").fetchone()[0])
        if self.state != "reading":
            raise RecoveryError("unknown phase")
        return None


@contextmanager
def checkpoint(path: Path, binding):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RecoveryError("task already active") from exc
        db = sqlite3.connect(path)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS task(id INTEGER PRIMARY KEY,"
                    "binding TEXT,phase TEXT,sent TEXT,result TEXT)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS decision(seq INTEGER PRIMARY KEY,"
                    "stamp TEXT,payload TEXT)"
                )
                tag = digest(binding)
                db.execute("INSERT OR IGNORE INTO task VALUES(1,?,'reading',NULL,NULL)", (tag,))
                if db.execute("SELECT binding FROM task").fetchone()[0] != tag:
                    raise RecoveryError("task or runtime changed")
            yield Checkpoint(db)
        finally:
            db.close()


class Guard:
    def __init__(self, browser, journal):
        self.browser = browser
        self.journal = journal

    def __getattr__(self, name):
        return getattr(self.browser, name)

    def submit(self, urls):
        self.journal.barrier(urls)
        return self.browser.submit(urls)


class Resumable:
    def __init__(self, client, journal, live, signature, replay, parent):
        self.client = client
        self.decisions = client.decisions
        self.journal = journal
        self.live = live
        self.signature = signature
        self.replay = replay
        self.parent = parent

    def __call__(self, request, stage, at, feedback):
        key = digest([self.live.trace, self.signature(request), stage, at, feedback])
        saved = self.journal.lookup(key)
        if saved is not None:
            tape = self.replay(saved, self.parent)
            value = tape(request, stage, at, feedback)
            if tape.used != len(saved):
                raise RecoveryError("invalid decision checkpoint")
            self.decisions.extend(saved)
            return value
        begin = len(self.decisions)
        value = self.client(request, stage, at, feedback)
        self.journal.append(key, self.decisions[begin:])
        return value


def episode(
    *,
    session,
    policy,
    arm,
    model,
    browser_factory,
    capture,
    parent=(),
    wrap=lambda client: client,
    journal: Checkpoint | None = None,
    signature=None,
    replay=None,
):
    if journal is not None:
        existing = journal.result()
        if existing is not None:
            return existing
    model.reset(parent)
    log: dict[str, Any] = {}
    vectors: dict = {}
    with session as live, capture(vectors):
        browser = browser_factory(live)
        client = model
        if journal is not None:
            browser = Guard(browser, journal)
            client = Resumable(model, journal, live, signature, replay, parent)
        policy(live.goal, arm, browser, wrap(client), log)
        row = dict(
            goal=live.goal,
            trace=live.trace,
            host=live.audit(),
            operations=browser.ops,
            decisions=model.decisions,
            verification=log,
            vectors=vectors,
        )
        if journal is not None:
            journal.finish(row)
        return row
