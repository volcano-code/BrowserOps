"""Synthetic, label-free storefronts, isolated grading and exact browser replay."""

import json
import os

import pytest

from evals.miniwob import native35, native37, replay34, replay37
from evals.miniwob import wdc38 as w


def url(shop, key):
    return w.SHOPS[shop] + f"/product/{key:024x}"


def product(name="blue widget", desc="spare wheel"):
    return dict(title=name, description=desc)


def rows() -> list[dict]:
    return [
        dict(id=i, cluster_id=i // 2, label=i // 2, unseen=True, title="widget") for i in range(80)
    ]


def test_stable_held_out_entity_assignment():
    sample = rows()
    tasks, gold, count = w._sample(sample)
    assert (tasks, gold, count) == w._sample(list(reversed(sample)))
    assert [t["id"] for t in tasks] == ["w01", "w02", "w03", "w04"]
    products = w._products(sample)
    ids = {w._url(t["id"]): t["label"] for t in sample}
    observed = set()
    for i, t in enumerate(tasks, 1):
        (ref,) = native35.references(t["goal"])
        (target,) = gold[t["id"]]
        assert ref.startswith(w.SHOPS[i] + "/") and not target.startswith(w.SHOPS[i] + "/")
        assert target not in t["goal"] and target in products
        assert ids[target] == ids[ref] and ids[ref] not in observed
        observed.add(ids[ref])
        assert set(t) == {"goal", "id", "family"}
    assert len(observed) == 4


@pytest.mark.parametrize("change", [{"unseen": False}, {"label": -1}, {"id": 1}])
def test_wrong_partition(change):
    data = rows()
    data[0].update(change)
    with pytest.raises(ValueError):
        w._sample(data)


def test_read_only_catalogue_projection():
    projected = w._products(rows())
    assert projected == w._products([dict(id=r["id"], title="widget") for r in rows()])
    assert all(set(k) == {"title", "description"} for k in projected.values())
    assert w._clean("  a\nhttps://shop.example/product/3/  b ") == "a b"
    for invalid in (rows() + rows(), [dict(title=" ", id=5)]):
        with pytest.raises(ValueError):
            w._products(invalid)


def test_digest_pinning(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_bytes(b"{}")
    with pytest.raises(ValueError):
        w.load(tmp_path)
    with pytest.raises(ValueError):
        w.build(manifest, tmp_path)
    data: dict = dict(sha256=w.ZIP_SHA, member_sha256=w.MEMBER_SHA, files={})
    for name in ("gold.json", "tasks.json", "catalog.json", "NOTICE.md"):
        data["files"][name] = w._digest(b"{}")
        (tmp_path / name).write_bytes(b"{}")
    manifest.write_bytes(w._encode(data))
    monkeypatch.setattr(w, "PANEL_SHA", w._digest(manifest.read_bytes()))
    assert w.load(tmp_path) == ({}, {})
    for name in data["files"]:
        path = tmp_path / name
        path.write_bytes(b"[]")
        with pytest.raises(ValueError):
            w.load(tmp_path)
        path.write_bytes(b"{}")


def test_search_and_pagination():
    catalog = {url(1, i): product() for i in range(11)}
    catalog[url(2, 1)] = product()
    store = w.Storefront(catalog)
    site = w.SHOPS[1]
    first = store.render(site + "/?s=WiDGet")
    second = store.render(site + "/?s=widget&paged=2")
    assert first.count("<article") == 8 and "Next page" in first
    assert second.count("<article") == 3 and "Next page" not in second
    assert url(1, 0) not in second and url(1, 10) not in first and url(2, 1) not in first
    assert len(store.results(site, "WHEEL")) == 11
    assert store.results(site, "notthere") == []
    assert store.results(site, "+") == []
    assert url(1, 1) not in store.render(site + "/")


def test_renderer_never_interprets_page_content():
    store = w.Storefront({url(1, 1): product("<script>hi()</script>", "<iframe>")})
    assert "<script>" not in store.render(url(1, 1))
    assert "<iframe>" not in store.render(url(1, 1))
    assert "<script>" not in store.render(w.SHOPS[1] + "/?s=<script>")
    assert "&lt;script&gt;" in store.render(url(1, 1))


@pytest.mark.parametrize(
    "extra",
    [
        "/invalid",
        "/?s=a&s=b",
        "/?s=a&label=1",
        "/?s=abc#fragment",
        "/?s=abc&paged=-1",
        "/product/invalid",
        "/product/invalid/?s=a",
    ],
)
def test_unbound_route(extra):
    store = w.Storefront({url(1, 2): product()})
    assert not store.render(w.SHOPS[1] + extra)
    assert not store.render("https://unrelated.invalid/")


@pytest.mark.parametrize(
    "bad",
    [
        "http://localhost:18081/product/abc",
        "https://other.invalid/",
        url(1, 1) + "?cluster=3",
        url(1, 1) + "#fragment",
    ],
)
def test_catalogue_cannot_route_elsewhere(bad):
    with pytest.raises(ValueError):
        w.Storefront({bad: product()})


def test_catalogue_cannot_export_label():
    with pytest.raises(ValueError):
        w.Storefront({url(1, 1): dict(product(), label=123)})


def scenario(monkeypatch):
    task = dict(id="fake", goal="<task>Find a match for " + url(1, 1) + "</task>", family="wdc")
    answers = [url(2, 1)]
    catalogue = {url(i, 1): product() for i in w.SHOPS}
    catalogue.update({url(2, i): product() for i in range(2, 13)})
    monkeypatch.setattr(w, "load", lambda p: ([task], {task["id"]: answers}))
    monkeypatch.setattr(w, "_catalogue", lambda p: catalogue)
    return task, answers


def test_session_binds_assignment(monkeypatch, tmp_path):
    task, answers = scenario(monkeypatch)
    with pytest.raises(ValueError, match="unbound WDC"):
        w.Session(tmp_path, dict(task, id="wrong"), answers)
    with pytest.raises(ValueError, match="unbound WDC"):
        w.Session(tmp_path, task, [url(3, 1)])


@pytest.mark.browser
@pytest.mark.skipif(not os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE"), reason="needs Chromium")
def test_native_operations_repeat_and_tape(monkeypatch, tmp_path):
    task, answers = scenario(monkeypatch)
    with w.Session(tmp_path, task, answers) as live:
        with pytest.raises(ValueError, match="grounded"):
            live.submit(answers)
        b = native35.Browser(live)
        b.reference(native35.references(live.goal)[0])
        for shop in w.SHOPS:
            b.search(shop, "widget")
            if b.has_next:
                b.next_page(shop)
        target = b.inspect(2, native37.slot(1, 0))
        b.submit([target["url"]])
        result: dict = dict(goal=live.goal, trace=live.trace, operations=b.ops, host=live.audit())
    assert replay34.coverage(result, answers)["strict"]
    assert result["host"]["visited_count"] == 1
    assert all("image" not in f for f in result["trace"])
    transcript = replay37.Tape(json.loads(json.dumps(result)), "synthetic")
    with w.Session(tmp_path, task, answers) as rerun:
        for op in result["operations"]:
            getattr(transcript, op["op"])(*op["args"])
            getattr(rerun, op["op"])(*op["args"])
        assert transcript.position == len(result["trace"])
        assert rerun.trace == result["trace"] and rerun.audit() == result["host"]
