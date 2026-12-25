import json

import pytest

from evals.miniwob import challenge36


def products(n=2):
    return [dict(url=f"hidden-{i}", title=f"Product {i}", price="15") for i in range(n)]


def test_remove_only():
    def judge(request, *args):
        data = json.loads(request.messages[1]["content"])
        assert set(data) == {"task", "offers"} and "hidden" not in str(data)
        return dict(p1="wrong_role", p2="eligible")

    result = challenge36.review("Select items", products(), judge, 2)
    assert result["urls"] == ["hidden-1"] and result["status"] == "checked"


@pytest.mark.parametrize(("amount", "budget"), [(2, 1), (0, 5), (21, 6)])
def test_insufficient_evidence_or_budget(amount, budget):
    r = challenge36.review("Find products", products(amount), lambda *_: pytest.fail(), budget)
    assert r["status"] == "unchanged" and len(r["urls"]) == amount


def test_invalid_keeps_original():
    def invalid(*args):
        raise ValueError("invalid model response")

    r = challenge36.review("Find offers", products(), invalid, 3)
    assert r["status"] == "invalid" and len(r["urls"]) == 2


def test_prefix_integrity():
    challenge36.same([dict(action="search", image="1")], [dict(action="search", image="2")])
    with pytest.raises(ValueError, match="changed observation"):
        challenge36.same([dict(action="search")], [dict(action="submit")])
