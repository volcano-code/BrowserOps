import pytest

from evals.miniwob import broaden35


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("SSD 500GB", "SSD"),
        ("2x16 DDR4 3200MHz", "DDR4"),
        ("MX500 4TB", "MX500"),
        ("processor over 3000", "processor"),
        ("https://shop.invalid/product/abc", ""),
        ("1 2 3", ""),
    ],
)
def test_relax(phrase, expected):
    assert broaden35.broaden(dict(query=phrase), []) == expected


def test_skip_normalized_duplicates():
    plan = dict(query="8GB memory", category="Memory")
    assert broaden35.broaden(plan, ["memory"]) == "RAM"
    assert not broaden35.broaden(plan, ["memory", "ram"])


def test_only_probe_previously_visited_shops():
    row = dict(
        verification=dict(plan=dict(query="SSD 1TB")),
        trace=[
            dict(action="search", query="SSD", shop=1),
            dict(action="search", query="SSD 1TB", shop=3),
        ],
    )
    assert broaden35.queries(row) == {3: "SSD"}
