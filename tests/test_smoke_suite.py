"""The source-only smoke selection must remain a subset of public development cases."""

from pathlib import Path

from browserops_agent.evaluation import load_suite

SUITES = Path(__file__).resolve().parents[1] / "evals" / "opsbench"


def test_smoke_suite_covers_each_goal_once_with_unchanged_development_cases():
    public = load_suite(SUITES / "tasks.readonly.v2.json")
    smoke = load_suite(SUITES / "smoke.v2.json")
    assert smoke.dataset_id == public.dataset_id
    assert smoke.schema_version == public.schema_version == 2
    assert len(smoke.cases) == 5
    assert all(case.split == "development" and case in public.cases for case in smoke.cases)
    assert {case.task.goal.kind for case in smoke.cases} == {
        case.task.goal.kind for case in public.cases
    }
