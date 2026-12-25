import pytest

from browserops_agent import part_numbers as pn


@pytest.mark.parametrize("other", ["Acme DX-3315.123Z", "Acme DX-9912.121A"])
def test_family_match_wrong_suffix(other):
    assert pn.conflict("Acme DX-3315.121A", other)


@pytest.mark.parametrize(
    "other", ["Acme DX-3315.121A", "DX.3315-121a", "No code", "other QY-9999.99"]
)
def test_do_not_compare_unrelated_formats(other):
    assert not pn.conflict("Acme DX-3315.121A", other)


def test_warning_does_not_change_receipt():
    record = dict(
        result=dict(
            requirements={"relation": "same"}, offers=[dict(url="x", title="DX-3315.121A-4MP")]
        ),
        events=[dict(kind="browser", stage="reference", title="DX-3315.121A")],
    )
    updated = pn.annotate(record)
    assert updated["review_urls"] == ["x"] and updated["result"] == record["result"]
    assert "review_urls" not in record


def test_compatibility_does_not_require_same_number():
    assert pn.filter_same("compatible", ["DX-3315.121A"], {"x": "DX-3315.123A"}, ["x"]) == ["x"]
