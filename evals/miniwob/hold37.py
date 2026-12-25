"""Lock ESCI US test positions 33–160 after the first 32-query R37 experiment.

Use Python 3.12 and duckdb==1.4.4 on the data host. The original esci37 outputs
go in the primary folder. The separate destination contains test data only.
"""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path

from evals.miniwob import esci37 as base

COUNT = 128
PRIMARY = "99f2d18ef88abe4b95ac8b095cada82ed63ac7436d2de7166837023e7e8de9b7"


def reserve(rows, original) -> dict:
    """Check the entire former allocation before reserving the consecutive suffix."""
    if base.reserve(rows) != original:
        raise ValueError("different primary reservation")
    excluded = original["ids"]
    offset = len(excluded["test"])
    pool = {str(uid) for group, uid in rows if group == "test"}
    ordered = sorted(pool, key=lambda uid: (base.key(base.QUERY_PREFIX + uid), uid))
    chosen = ordered[offset : offset + COUNT]
    if ordered[:offset] != excluded["test"] or len(chosen) != COUNT:
        raise ValueError("wrong prefix or incomplete extension")
    if set(chosen) & (set(excluded["test"]) | set(excluded["train"])):
        raise ValueError("query reused")
    return dict(
        original,
        ids={"test": chosen},
        excluded=excluded,
        first_position=offset + 1,
        last_position=offset + COUNT,
        primary_sha256=PRIMARY,
    )


def primary(root):
    """Verify main data hashes without loading any judgements."""
    if base.digest(root / "manifest.json") != PRIMARY:
        raise ValueError("wrong primary manifest")
    manifest = json.loads((root / "manifest.json").read_bytes())
    for name in ("reservation.json", "train.jsonl", "test.jsonl"):
        if base.digest(root / name) != manifest["sha256"][name]:
            raise ValueError("wrong primary data")
    return json.loads((root / "reservation.json").read_bytes())


def overlap(cases, previous):
    def queries(group):
        return {base.compact(r["query"]).casefold() for r in group}

    def products(group):
        return {p["id"] for r in group for p in r["items"]}

    if {r["id"] for r in cases} & {r["id"] for r in previous} or queries(cases) & queries(previous):
        raise ValueError("query overlaps a prior split")
    return len(products(cases) & products(previous))


def save(root, reservation, panel, main, version) -> dict:
    cases, labels = panel
    if [r["id"] for r in cases] != reservation["ids"]["test"] or len(cases) != COUNT:
        raise ValueError("changed selection")
    shared = {}
    for split, ids in reservation["excluded"].items():
        previous = [json.loads(s) for s in (main / f"{split}.jsonl").read_bytes().splitlines()]
        if [r["id"] for r in previous] != ids:
            raise ValueError("changed excluded queries")
        shared[split] = overlap(cases, previous)
    sizes = [len(r["items"]) for r in cases]
    hashes = {
        "reservation.json": base.digest(root / "reservation.json"),
        "test.jsonl": base.frozen(root / "test.jsonl", b"".join(base.encode(r) for r in cases)),
        "test-labels.json": base.frozen(root / "test-labels.json", base.encode(labels)),
    }
    result = dict(
        duckdb=version,
        sha256=hashes,
        summaries=dict(
            test=dict(groups=len(cases), pairs=sum(sizes), minimum=min(sizes), maximum=max(sizes))
        ),
        shared_product_ids=shared,
        shared_normalized_queries=0,
        shared_query_ids=0,
    )
    base.frozen(root / "manifest.json", base.encode(result))
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inputs", type=Path)
    cli.add_argument("primary", type=Path)
    cli.add_argument("destination", type=Path)
    cli.add_argument("--download", action="store_true")
    cli.add_argument("--reserve-only", action="store_true")
    args = cli.parse_args()
    duckdb = importlib.import_module("duckdb")
    if duckdb.__version__ != "1.4.4":
        cli.error("requires duckdb==1.4.4 on the preparation host")
    previous = primary(args.primary)
    args.inputs.mkdir(parents=True, exist_ok=True)
    dest = args.destination
    dest.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(":memory:", config={"threads": 2, "memory_limit": "1GB"}) as db:
        examples = base.source(args.inputs, "examples", args.download)
        db.read_parquet(str(examples)).create_view("examples")
        rows = db.execute(
            """SELECT DISTINCT split, query_id FROM examples
               WHERE product_locale='us' AND small_version=1"""
        ).fetchall()
        reservation = reserve(rows, previous)
        print(
            "Reservation SHA256", base.frozen(dest / "reservation.json", base.encode(reservation))
        )
        if not args.reserve_only:
            products = base.source(args.inputs, "products", args.download)
            panel = base.materialize(db, products, reservation)["test"]
            result = save(dest, reservation, panel, args.primary, duckdb.__version__)
            print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
