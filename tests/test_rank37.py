"""Local feature extraction, vector evidence and permutation guarantees."""

import base64
import struct

import httpx
import pytest

from evals.miniwob import rank37 as rank


def unit(i):
    vector = [0.0] * 1024
    vector[i] = 1
    return vector


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A USB-C Dock for １２v", ["usb", "c", "dock", "12v"]),
        ("THE Item 32GB with DDR5", ["item", "32gb", "ddr5"]),
        ("", []),
        ("in the", []),
        ("eau de toilette", ["eau", "de", "toilette"]),
    ],
)
def test_tokens(text, expected):
    assert rank.tokens(text) == expected


def test_id_boost_stable_and_ties(monkeypatch):
    monkeypatch.setattr(rank, "fetch", lambda _: pytest.fail("unexpected inference"))
    rows = [dict(title=t) for t in ("Lens", "Stand", "Lens N64", "Lens N64")]
    r = rank.rank("Lens N64", rows, dense=False)
    assert [x["index"] for x in r] == [2, 3, 0, 1]
    assert r[0]["score"] == r[1]["score"] and r[0]["lexical"] > r[2]["lexical"]
    assert not any(x["semantic"] for x in r)


def test_dense_fusion_and_replay(monkeypatch):
    calls = []

    def fetch(texts):
        calls.append(texts)
        return [unit(0 if s in ("sofa", "couch") else 1) for s in texts]

    monkeypatch.setattr(rank, "fetch", fetch)
    cards = [dict(title=s) for s in ("sofa cover", "couch", "couch")]
    assert rank.rank("sofa", cards, dense=False)[0]["index"] == 0
    evidence = {}
    with rank.capture(evidence):
        ranked = rank.rank("sofa", cards)
        assert rank.rank("sofa", cards) == ranked
    assert calls == [["sofa", "sofa cover", "couch"]]
    assert [r["index"] for r in ranked] == [1, 2, 0]
    monkeypatch.setattr(rank, "fetch", lambda _: pytest.fail("offline replay"))
    with rank.capture(evidence, replay=True):
        assert rank.rank("sofa", cards) == ranked
    with pytest.raises(ValueError, match="missing recorded"), rank.capture(evidence, replay=True):
        rank.rank("armchair", cards)
    with pytest.raises(ValueError, match="unbound vector"), rank.capture(evidence, replay=True):
        rank.rank("sofa", cards[1:])


@pytest.mark.parametrize(
    "v", [[0] * 1024, [float("nan")] * 1024, [float("inf")] * 1024, unit(1)[:20]]
)
def test_bad_vector(v, monkeypatch):
    monkeypatch.setattr(rank, "fetch", lambda texts: [v for t in texts])
    with pytest.raises(ValueError):
        rank.vectors(["title"])


def test_nested_capture(monkeypatch):
    monkeypatch.setattr(rank, "fetch", lambda texts: [unit(0) for _ in texts])
    a, b = {}, {}
    with rank.capture(a):
        rank.vectors(["a"])
        with rank.capture(b):
            rank.vectors(["b"])
        rank.vectors(["c"])
    assert len(a) == 2 and len(b) == 1 and a.keys().isdisjoint(b)
    assert next(iter(b.values())) == base64.b64encode(struct.pack("<1024f", *unit(0))).decode()


def test_embedding_identity(monkeypatch):
    create = httpx.Client

    def serve(req):
        assert req.url.host == "127.0.0.1"
        assert req.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [dict(name=rank.MODEL, digest="wrong")]})

    monkeypatch.setattr(
        rank.httpx, "Client", lambda **kw: create(**kw, transport=httpx.MockTransport(serve))
    )
    with pytest.raises(ValueError, match="weights"):
        list(rank.fetch(["A"]))


@pytest.mark.parametrize("bad", ["0", "-1", "65536", "443/other", "http://bad", ""])
def test_bad_port(monkeypatch, bad):
    monkeypatch.setenv("BROWSEROPS_EMBED_PORT", bad)
    with pytest.raises(ValueError):
        rank.endpoint("BROWSEROPS_EMBED_PORT", 11434)


def test_empty():
    assert rank.rank("", []) == []
    for task, title in [(" ", "title"), ("task", " ")]:
        with pytest.raises(ValueError):
            rank.rank(task, [dict(title=title)])
