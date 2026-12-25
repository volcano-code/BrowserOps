"""Synthetic offline shelf with poisoned titles and unseen pages."""

import copy
import json

import pytest

from evals.miniwob import external37 as ex
from evals.miniwob import panels37 as p
from evals.miniwob import rank37, shop37, verify37


def case() -> dict:
    items = [dict(id=f"secret-{i}", title=f"x{i} paper clip") for i in range(19)]
    return dict(id="private-query-id", query="paper clip", items=items)


def fake(client, req, engine):
    assert "secret" not in json.dumps(req) and "private-query" not in json.dumps(req)
    name, _, _, ctx = ex.ENGINES[engine]
    return dict(
        content="2",
        stop="stop",
        model=name,
        input=130,
        output=2,
        duration_ns=12,
        options=dict(num_ctx=ctx, temperature=0, num_predict=16),
    )


@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setattr(ex, "ask", fake)
    monkeypatch.setattr(rank37, "fetch", lambda texts: [[1.0] + [0.0] * 1023 for _ in texts])


@pytest.mark.parametrize("engine", ex.ENGINES)
@pytest.mark.parametrize("arm", p.EXTERNAL)
def test_bound_replay(mock, arm, engine, monkeypatch):
    task = case()
    row: dict = ex.execute(task, arm, engine, None)
    assert row["pick"] == row["ranked"][1]
    assert len(row["vectors"]) > 0 if arm not in ("first", "sparse37") else not row["vectors"]
    assert len(row["visible"]) == (8 if arm in ("first", "single37") else 19)
    monkeypatch.setattr(ex, "ask", lambda *_: pytest.fail("no model"))
    monkeypatch.setattr(rank37, "fetch", lambda *_: pytest.fail("no vectors"))
    assert ex.execute(task, arm, engine, None, record=row) == row
    for key in ("visible", "steps", "request", "pick", "ranked"):
        bad: dict = copy.deepcopy(row)
        if key == "request":
            bad["report"]["request"] = {}
        else:
            bad[key] = "overtamper"
        with pytest.raises(ValueError):
            ex.execute(task, arm, engine, None, record=bad)


@pytest.mark.parametrize("text", ["{}", "true", "0", "-1", "2.0", "8", "2 2", "null", "", None])
def test_no_unbound_choice(text):
    assert shop37.parse(text, 5) == 0


def test_malformed_model_abstains(mock, monkeypatch):
    monkeypatch.setattr(ex, "ask", lambda *a: dict(fake(*a), content="1", stop="length"))
    row: dict = ex.execute(case(), "first", "qwen", None)
    assert row["pick"] == "" and row["steps"][-1]["op"] == "abstain"


@pytest.mark.parametrize("positions", [[0, 0], [-1], [True], [8], [14], [1.5]])
def test_unobserved(positions):
    store = shop37.Store(case())
    store.read(0)
    with pytest.raises(ValueError, match="unseen"):
        store.show(positions)


def test_no_future_signal(monkeypatch, mock):
    observed = []

    def reject(history, site, term, move, available, remaining, *, model):
        observed.extend(history[-1]["titles"])
        return dict(allow=False, value=0.2)

    monkeypatch.setattr(shop37.yield37, "forecast", reject)
    task = case()
    result = ex.execute(task, "hybrid37", "qwen", None)
    for c in task["items"][8:]:
        c["title"] = "unobservable"
    assert ex.execute(task, "hybrid37", "qwen", None) == result
    assert len(observed) == 16 and all(x != "unobservable" for x in observed)
    assert len(ex.execute(task, "all37", "qwen", None)["visible"]) == 19


def test_bad_data(tmp_path):
    (tmp_path / "test.jsonl").write_text("[]")
    with pytest.raises(ValueError):
        ex.cases(tmp_path)
    with pytest.raises(ValueError):
        verify37.checked(tmp_path / "test.jsonl", p.TEST)
    with pytest.raises(ValueError):
        ex.registry(tmp_path, "cloud")


def test_invalid_page():
    s = shop37.Store(case())
    with pytest.raises(ValueError):
        s.read(1)
    s.read(0)
    with pytest.raises(ValueError):
        s.read(0)
    with pytest.raises(ValueError):
        s.submit(3)
    with pytest.raises(ValueError):
        shop37.decide("q", "bogus", None, None, None)
    with pytest.raises(ValueError):
        shop37.decide("q", "first", lambda _: ([], False), None, None)


def test_journal_integrity(mock, tmp_path):
    task = case()
    row: dict = ex.execute(task, "first", "qwen", None)
    journal = ex.trace.RunJournal(tmp_path / "sample")
    h = ex.header(task, "first", "qwen", "chromium")
    journal.append("run_started", h)
    with pytest.raises(ValueError):
        ex.read(tmp_path / "sample", task, "first", "qwen")
    journal.append("episode", row)
    journal.append("run_finished", dict(episodes=1))
    assert ex.read(tmp_path / "sample", task, "first", "qwen")[:2] == (h, row)
    with pytest.raises(ValueError):
        ex.read(tmp_path / "sample", task, "first", "r1")
