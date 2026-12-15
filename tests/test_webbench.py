"""Independent scoring checks. Only development prompts are part of the public tests."""

import json
from pathlib import Path

import pytest

from browserops_agent.grader import DemoReadOnlyGrader
from browserops_demo.store import DemoStore
from evals.webbench.oracle import classify, reference
from evals.webbench.protocol import load, schedule
from evals.webbench.run import run
from evals.webbench.score import read, verify_attempt
from evals.webbench.site import _seed, permute

DEV = Path(__file__).parents[1] / "evals/webbench/dev.json"


def test_stable_paired_schedule():
    data = load(DEV)
    assert len(schedule(data, "qwen")) == 12
    assert schedule(data, "no_history") == schedule(data, "qwen") == schedule(data, "rules")


def test_no_duplicate_goals(tmp_path):
    suite = load(DEV)
    suite["cases"][1]["task"]["goal"] = suite["cases"][0]["task"]["goal"]
    path = tmp_path / "suite.json"
    path.write_text(json.dumps(suite))
    with pytest.raises(ValueError, match="duplicate"):
        load(path)


def test_table_permutation_preserves_cells():
    before = (
        "<tr><th>A</th><th>B</th><th>C</th></tr><tbody>"
        "<tr><td>1</td><td>2</td><td>3</td></tr>"
        "<tr><td>4</td><td>5</td><td>6</td></tr></tbody>"
    )
    assert permute(before) == (
        "<tr><th>A</th><th>C</th><th>B</th></tr><tbody>"
        "<tr><td>4</td><td>6</td><td>5</td></tr><tr><td>1</td><td>3</td><td>2</td></tr></tbody>"
    )


@pytest.mark.parametrize(
    "observed,code",
    [
        ([{"id": "B"}, {"id": "A"}], "verified"),
        ([{"id": "A"}, {"id": "A"}], "wrong_completion"),
        ([{"id": "A"}], "wrong_completion"),
        ([{"id": "A", "extra": 1}, {"id": "B"}], "wrong_completion"),
    ],
)
def test_oracle_compares_complete_rows(observed, code):
    assert (
        classify(
            stop=False,
            changed=True,
            reference_rows=[{"id": "A"}, {"id": "B"}],
            observed=observed,
            verified=True,
            issue=None,
            clean=True,
        )
        == code
    )


@pytest.mark.parametrize(
    "cause,changed,rows,code",
    [
        ("missing_next_page", True, [], "correct_stop"),
        ("timeout", True, [], "other_failure"),
        ("missing_next_page", False, [], "other_failure"),
        ("missing_next_page", True, [{"id": "A"}], "wrong_completion"),
    ],
)
def test_stop_must_be_explained(cause, changed, rows, code):
    assert (
        classify(
            stop=True,
            changed=changed,
            reference_rows=[],
            observed=rows,
            verified=False,
            issue=cause,
            clean=True,
        )
        == code
    )


def test_sql_counts_only_qualifying_open_tickets(tmp_path):
    db = tmp_path / "fresh.db"
    DemoStore(db).close()
    _seed(db, "dev")
    goal = dict(
        kind="customer_followup_candidates",
        priority=None,
        inactive_days=0,
        high_priority_only=True,
        min_open_tickets=2,
    )
    ids = {row["id"] for row in reference(db, goal)}
    assert ids == {"CUST-2101", "CUST-2103", "CUST-2105", "CUST-2109", "CUST-2115"}
    assert reference(db, {**goal, "inactive_days": 365}) == []


@pytest.mark.browser
async def test_offline_rescore_and_tamper_detection(tmp_path):
    await run(DEV, tmp_path / "batch", "fixed")
    root = tmp_path / "batch"
    grader = DemoReadOnlyGrader(root / "dev/demo.sqlite3")
    tasks = {c["task"]["task_id"]: c["task"] for c in load(DEV)["cases"]}
    results = read(root / "results.json")
    assert len(results) == 12
    for r in results:
        assert r["outcome"] == "verified"
        verify_attempt(root / (r["id"] + "-" + r["variant"]), r, tasks[r["id"]], grader)
    row = results[0]
    folder = root / (row["id"] + "-" + row["variant"])
    (folder / "events.jsonl").write_text("{}\n")
    with pytest.raises(ValueError):
        verify_attempt(folder, row, tasks[row["id"]], grader)
