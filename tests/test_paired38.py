"""The WDC continuation must preserve R37/R38 pairing, independent runtime and trial budgets."""

from types import SimpleNamespace

import pytest

from evals.miniwob import paired38 as m
from evals.miniwob import panels38 as p


@pytest.fixture
def setup_panel(tmp_path, monkeypatch):
    cases = [{"id": f"w{i:02d}"} for i in range(5, 9)]
    gold = {c["id"]: [c["id"] + "-url"] for c in cases}
    rows = {}
    for c in cases:
        for arm in (p.OLD, p.NEW):
            folder = tmp_path / c["id"] / arm
            folder.mkdir(parents=True)
            (folder / "events.jsonl").touch()
            rec: dict = dict.fromkeys(m.audit38.TOTALS, 0)
            rec.update(
                id=c["id"],
                engine="32b",
                chromium="chrome",
                replay=True,
                arm=arm,
                strict=arm == p.NEW,
                exact_score=1,
            )
            rows[(c["id"], arm)] = rec

    def panel(directory, secondary):
        assert directory == tmp_path and secondary
        return tmp_path, None, cases, gold, None, m.veto38.assets(), "lock"

    def record(folder, case, labels, sources, lock):
        assert folder.parent.name == case["id"] and labels == gold[case["id"]]
        assert ("paired38.py" in sources) == (folder.name == p.OLD)
        assert lock == "lock"
        return rows[case["id"], folder.name]

    monkeypatch.setattr(m.veto38, "panel", panel)
    monkeypatch.setattr(m.audit38, "record", record)
    return SimpleNamespace(root=tmp_path, rows=rows, cases=cases)


def test_posthoc_direction(setup_panel):
    data = m.audit(setup_panel.root)
    assert len(data["rows"]) == 8
    assert data["results"]["paired"][p.OLD]["win"] == [c["id"] for c in setup_panel.cases]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("engine", "8b"),
        ("chromium", "wrong"),
        ("arm", p.NEW),
        ("id", "w03"),
        ("replay", False),
    ],
)
def test_mismatch_rejected(setup_panel, key, value):
    setup_panel.rows["w06", p.OLD][key] = value
    with pytest.raises(ValueError):
        m.audit(setup_panel.root)


def test_no_unregistered_control(setup_panel):
    (setup_panel.root / "events.jsonl").touch()
    with pytest.raises(ValueError):
        m.audit(setup_panel.root)


def test_control_does_not_overwrite(setup_panel, monkeypatch):
    monkeypatch.setattr(m.run, "preflight", lambda: "chrome")
    monkeypatch.setattr(m.run38, "read", lambda _: ({"arm": p.NEW}, {}, ""))
    with pytest.raises(ValueError, match="different supplementary control"):
        m.batch(setup_panel.root, SimpleNamespace(check=lambda: "32b"))
