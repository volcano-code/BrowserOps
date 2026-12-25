"""Matched 32B trials on separately authored tasks. Keep the answer key out of policy state."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from evals.miniwob import native32, panels37

OLD = "hybrid37"
NEW = "adaptive38"
STATIC = "static38"
SIMPLE = "legacy_review38"
FREE = "ungated38"
ARMS = (OLD, NEW, STATIC, SIMPLE, FREE)
FAMILIES = ("medium", "hard", "transfer")
MODEL = panels37.LARGE
DIGEST = panels37.R1
ACTIONS = panels37.ACTION_LIMIT
CALLS = panels37.CALL_LIMIT
CONTEXT = 8192
IDS = tuple(f"b{i:02}" for i in range(1, 13))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(directory):
    return {name: sha(directory / name) for name in ("tasks.json", "gold.json")}


def valid(url):
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    return (
        url == f"http://{parts.netloc}{parts.path}"
        and f"http://{parts.netloc}" in native32.SHOPS.values()
        and bool(native32.PRODUCT.fullmatch(parts.path))
        and not url.endswith("/")
        and native32.allowed(url, "document")
    )


def load(directory, lock):
    if manifest(directory) != lock:
        raise ValueError("panel digest changed")
    rows = json.loads((directory / "tasks.json").read_bytes())
    answers = json.loads((directory / "gold.json").read_bytes())
    if [r["id"] for r in rows] != list(IDS) or set(answers) != set(IDS):
        raise ValueError("unexpected task allocation")
    if len({r["goal"] for r in rows}) != len(IDS):
        raise ValueError("repeated task")
    for i, r in enumerate(rows):
        if (
            set(r) != {"id", "goal", "family"}
            or r["family"] != FAMILIES[i // 4]
            or not r["goal"].strip()
        ):
            raise ValueError("bad task schema")
        urls = answers[r["id"]]
        if not urls or len(set(urls)) != len(urls) or not all(map(valid, urls)):
            raise ValueError("invalid target set")
    return {r["id"]: r for r in rows}, answers


LOCK = {
    "tasks.json": "81ce73ea48f8b046a371a0516fc0d5a36dcb689e968d5ceda37cc741cd29f8b5",
    "gold.json": "6c7f518415b479290960a671288f9178beabbe6692b1bc1f911d73664a5747cd",
}
