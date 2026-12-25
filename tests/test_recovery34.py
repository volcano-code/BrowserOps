import json

import jsonschema
import pytest

from evals.miniwob import panels34 as p
from evals.miniwob import planning33, recovery34


def test_reference_slug_is_model_context_not_a_hard_limit():
    task = "Find an equivalent to http://localhost:1234/product/kit-3-6ghz . At least 2TB."
    clean = recovery34.isolate(task)
    assert "6ghz" not in clean and "2TB" in clean
    req = planning33.request("review", {"task": clean}, {"mode": planning33.enum("all")})
    restored = recovery34.restore(req, task)
    assert json.loads(restored.messages[1]["content"]) == {"task": task}
    assert json.loads(req.messages[1]["content"])["task"] == clean
    with pytest.raises(ValueError):
        recovery34.restore(req, "changed")


def test_invalid_array_retry_is_distinct_and_honors_previous_capacity():
    schema = {
        "open": dict(
            type="array", items=planning33.enum("2", "3", "9"), maxItems=2, uniqueItems=True
        ),
        "next_site": planning33.enum("4"),
    }
    req = planning33.request("choose", {"task": "drives"}, schema)
    second = recovery34.retry(req)
    assert req.messages != second.messages and req.response_schema != second.response_schema
    d = dict(visit_2=True, visit_3=True, visit_9=True, next_site="4")
    jsonschema.validate(d, second.response_schema)
    assert recovery34.adapt(req, d) == {"open": ["2", "3"], "next_site": "4"}
    assert "visit_2" in d


def test_only_one_changed_retry_on_invalid_plan():
    sent = []

    def fail(req, *a):
        sent.append(req)
        return None

    with pytest.raises(ValueError, match="invalid model"):
        recovery34.research("Find a phone", None, fail, {})
    assert len(sent) == 2 and sent[0] != sent[1]


def test_supplement_never_changes_the_allocation():
    assert set(recovery34.CASES) <= set(range(1, len(p.CASES["transfer"]) + 1))
    assert len(list(p.registry())) == 96
