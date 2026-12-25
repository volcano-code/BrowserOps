"""Rerank observed product cards with BM25, literal identifiers and local BGE-M3."""

from __future__ import annotations

import base64
import hashlib
import math
import os
import re
import struct
import unicodedata
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

MODEL = "bge-m3:latest"
DIGEST = "7907646426070047a77226ac3e684fbbe8410524f7b4a74d02837e43f2146bab"
_TARGET: ContextVar = ContextVar("embeddings", default=None)
_STOP = set(
    "a an the for with of in to my this is are want i as at by you need and on please".split()
)


def tokens(text):
    return [
        word
        for word in re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())
        if word not in _STOP
    ]


def lexical(query, titles):
    """Positive IDF, k1=1.2, b=.75, plus an exact identifier coverage bonus."""
    q = set(tokens(query))
    codes = {w for w in q if any(c.isdigit() for c in w)}
    docs = [Counter(tokens(t)) for t in titles]
    df = Counter(w for doc in docs for w in doc)
    avg = sum(d.total() for d in docs) / max(1, len(docs)) or 1
    weights = {w: math.log1p((len(docs) - df[w] + 0.5) / (df[w] + 0.5)) for w in q}
    scores = []
    for d in docs:
        k = 1.2 * (0.25 + 0.75 * d.total() / avg)
        bm = math.fsum(weights[w] * d[w] * 2.2 / (k + d[w]) for w in sorted(q))
        fraction = len(q & d.keys()) / max(1, len(q))
        scores.append(bm + 0.6 * fraction + 1.5 * len(codes & d.keys()) / max(1, len(codes)))
    return scores


def endpoint(name, default):
    port = int(os.getenv(name, str(default)))
    if not 1 <= port <= 65535:
        raise ValueError("invalid local port")
    return f"http://127.0.0.1:{port}"


def fetch(texts):
    with httpx.Client(
        base_url=endpoint("BROWSEROPS_EMBED_PORT", 11434), timeout=180, trust_env=False
    ) as client:
        tags = client.get("/api/tags").raise_for_status().json()["models"]
        if {m["name"]: m["digest"] for m in tags}.get(MODEL) != DIGEST:
            raise ValueError("unexpected embedding weights")
        for i in range(0, len(texts), 12):
            chunk = texts[i : i + 12]
            data = (
                client.post(
                    "/api/embed",
                    json=dict(
                        model=MODEL,
                        input=chunk,
                        truncate=False,
                        options=dict(num_ctx=512, num_thread=4),
                    ),
                )
                .raise_for_status()
                .json()
            )
            if data["model"] != MODEL or len(data["embeddings"]) != len(chunk):
                raise ValueError("incomplete embeddings")
            yield from data["embeddings"]


@contextmanager
def capture(evidence, *, replay=False):
    """Bind every normalized input to its original float32 vector during offline replay."""
    used: set[str] = set()
    token = _TARGET.set((evidence, replay, used))
    try:
        yield
        if used != set(evidence):
            raise ValueError("unbound vector")
    finally:
        _TARGET.reset(token)


def vectors(texts):
    evidence, replay, used = _TARGET.get() or ({}, False, set())
    ids = [hashlib.sha256(text.encode()).hexdigest() for text in texts]
    missing = {k: t for k, t in zip(ids, texts, strict=True) if k not in evidence}
    if missing:
        if replay:
            raise ValueError("missing recorded vector")
        for key, v in zip(missing, fetch(list(missing.values())), strict=True):
            if len(v) != 1024:
                raise ValueError("unexpected embedding dimension")
            evidence[key] = base64.b64encode(struct.pack("<1024f", *v)).decode()
    result = []
    for k in ids:
        v = struct.unpack("<1024f", base64.b64decode(evidence[k], validate=True))
        if not 0.99 < math.fsum(x * x for x in v) < 1.01:
            raise ValueError("bad vector norm")
        used.add(k)
        result.append(v)
    return result


def rank(task: str, cards: list[dict], *, dense: bool = True) -> list[dict]:
    if not cards:
        return []
    if not task.strip() or any(not c["title"].strip() for c in cards):
        raise ValueError("missing query or title")
    titles = [c["title"][:300] for c in cards]
    literal = lexical(task, titles)
    semantic = [0.0] * len(cards)
    if dense:
        query, *docs = vectors([task[:480], *titles])
        semantic = [math.fsum(a * b for a, b in zip(query, d, strict=True)) for d in docs]

    # Rank fusion ignores query-dependent BM25 scale. Identical scores get equal votes.
    def votes(values):
        positions = {v: i for i, v in reversed(list(enumerate(sorted(values, reverse=True))))}
        return [1 / (8 + positions[v]) for v in values]

    lex, sem = votes(literal), votes(semantic)
    result = [
        dict(
            index=i,
            lexical=round(v, 8),
            semantic=round(semantic[i], 8),
            score=round(lex[i] + (1.2 * sem[i] if dense else 0), 10),
        )
        for i, v in enumerate(literal)
    ]
    return sorted(result, key=lambda v: (-v["score"], -v["lexical"], v["index"]))
