"""The same job may rebuild reads, never an uncertain write."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from browserops_agent import execution as e
from browserops_demo.market import MarketQuestion
from browserops_demo.market_queue import MarketQueue

OWNER = ("alice", "alpha", "db1")
REQ = MarketQuestion(question="Search keyboards", arm="precision40")


class FakeModel:
    def __init__(self):
        self.calls = 0
        self.decisions: list[dict] = []

    def reset(self, parent):
        self.decisions = []

    def __call__(self, req, *args):
        self.calls += 1
        turn = {"reply": {"choice": req}}
        self.decisions.append(turn)
        return turn["reply"]


class Tape:
    def __init__(self, turns, parent):
        self.used = 0
        self.turns = turns

    def __call__(self, req, *args):
        self.used += 1
        return self.turns[0]["reply"]


class Browser:
    def __init__(self, live):
        self.live = live
        self.ops: list = []

    def submit(self, urls):
        self.live.writes += 1
        if self.live.fault == "during":
            raise InterruptedError
        self.live.answer = "###".join(urls) or "Done"


def fixture_run(path, live, client, *, request="same"):
    def policy(goal, arm, browser, ask, log):
        first = ask(request, "plan", 0, "")
        if live.fault == "before":
            raise InterruptedError
        ask("check", "approve", 2, "")
        browser.submit([first["choice"]])

    with e.checkpoint(path, ["user", "task", "model"]) as journal:
        return e.episode(
            session=nullcontext(live),
            policy=policy,
            arm="test",
            model=client,
            browser_factory=Browser,
            capture=nullcontext,
            signature=str,
            replay=Tape,
            journal=journal,
        )


@pytest.fixture
def job(tmp_path):
    live = SimpleNamespace(goal="task", trace=[{"doc": "original"}], writes=0, fault="before")
    live.audit = lambda: dict(done=True, submitted=live.answer)
    return tmp_path / "task.sqlite", live, FakeModel()


def test_crash_before_submit_then_reopen_twice(job):
    path, live, client = job
    with pytest.raises(InterruptedError):
        fixture_run(*job)
    live.fault = None
    first = fixture_run(*job)
    assert fixture_run(*job) == first
    assert len(first["decisions"]) == client.calls == 2
    assert live.writes == 1
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("field", ["query", "observation"])
def test_changed_read_prefix_is_never_reused(job, field):
    _, live, client = job
    with pytest.raises(InterruptedError):
        fixture_run(*job)
    live.fault = None
    if field == "observation":
        live.trace.append({"page": "changed"})
    with pytest.raises(e.RecoveryError, match="changed"):
        fixture_run(*job, request="changed" if field == "query" else "same")
    assert live.writes == 0 and client.calls == 1


def test_uncertain_write_requires_review(job):
    _, live, model = job
    live.fault = "during"
    with pytest.raises(InterruptedError):
        fixture_run(*job)
    live.fault = None
    with pytest.raises(e.RecoveryError, match="unknown submission"):
        fixture_run(*job)
    assert live.writes == 1 and model.calls == 2


def test_concurrent_claim_and_identity(job):
    path = job[0]
    with e.checkpoint(path, "bound") as first:
        with pytest.raises(e.RecoveryError, match="already active"), e.checkpoint(path, "bound"):
            pytest.fail("double claim")
        first.barrier([])
        with pytest.raises(e.RecoveryError, match="duplicate"):
            first.barrier([])
        with pytest.raises(e.RecoveryError, match="unconfirmed"):
            first.finish({"host": {"submitted": "other", "done": True}})
    with pytest.raises(e.RecoveryError, match="changed"), e.checkpoint(path, "other"):
        pytest.fail("mismatched task")


def test_no_skip_checkpoint(job):
    with e.checkpoint(job[0], "x") as j:
        j.append("first", [{"reply": {}}])
    with e.checkpoint(job[0], "x") as j, pytest.raises(e.RecoveryError, match="unconsumed"):
        j.barrier([])


@pytest.fixture
def queues(tmp_path):
    a, b = MarketQueue(tmp_path), MarketQueue(tmp_path)
    uid = uuid4().hex
    a.submit(uid, OWNER, REQ)
    try:
        yield a, b, uid
    finally:
        a.close()
        b.close()


def test_queue_one_winner(queues):
    a, b, uid = queues
    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(lambda q: q.claim(uid), (a, b)))
    assert sum(bool(t) for t in tokens) == 1


def test_fencing_after_restart(queues):
    a, b, uid = queues
    token = a.claim(uid)
    assert a.save(uid, token, dict(elapsed=2, events=[{"test": 1}]), release=True)
    assert b.visible(OWNER)[0]["status"] == "interrupted"
    new = b.claim(uid)
    assert new != token
    assert not a.save(uid, token, {}) and not a.pulse(uid, token)
    assert not a.finish(uid, token, "completed", {})
    assert b.finish(uid, new, "completed", {"status": "ungraded"})
    assert a.visible(OWNER)[0]["attempts"] == 2
    assert a.visible(OWNER)[0]["events"] == [{"test": 1}]


@pytest.mark.parametrize(
    "owner", [("bob", "alpha", "db1"), ("alice", "beta", "db1"), ("alice", "alpha", "db2")]
)
def test_owner_scope(queues, owner):
    a, _, uid = queues
    assert not a.visible(owner) and not a.visible(owner, uid)


def test_cancel_wins(queues):
    a, b, uid = queues
    token = a.claim(uid)
    b.request_agent_run_cancel(uid)
    assert not a.pulse(uid, token)
    assert a.finish(uid, token, "completed", dict(offers=["wrong"]))
    item = b.visible(OWNER)[0]
    assert item["status"] == "cancelled" and item["result"] is None and not b.claim(uid)


def test_bounded_restart(queues):
    a, b, uid = queues
    for _ in range(3):
        assert a.save(uid, a.claim(uid), {}, release=True)
    assert b.visible(OWNER)[0]["status"] == "failed" and not b.claim(uid)


def test_duplicate_must_match(queues):
    a, b, uid = queues
    assert not b.submit(uid, OWNER, REQ)[1]
    with pytest.raises(ValueError):
        a.submit(uid, OWNER, MarketQuestion(question="Another task"))
