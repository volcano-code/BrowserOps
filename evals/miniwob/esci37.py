"""Freeze and materialise a label-blind sample of Amazon ESCI Task 1.

Usage with Python 3.12 and the optional preparation dependency duckdb==1.4.4:
    python -m evals.miniwob.esci37 DEST --download --reserve-only
    python -m evals.miniwob.esci37 DEST --download

Only the two inputs listed in SOURCES are required. The reservation step reads
query identifiers and split metadata only. The browser must consume only the
unlabelled test.jsonl. This module runs on the dataset preparation host.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import tempfile
import urllib.request
from pathlib import Path

REVISION = "7916cdf6ab75a462e77f20ab40428a10923998d5"
ROOT = f"https://github.com/amazon-science/esci-data/tree/{REVISION}"
MEDIA = f"https://media.githubusercontent.com/media/amazon-science/esci-data/{REVISION}"
SOURCES = {
    "examples": "4a735b693b4a424a6fc67f5be6e4c811495c488bbf66d02a602d308b2744263a",
    "products": "25124442d064d64b26f74082d6fa09438d679efc0c183cf28d19064a2b65a265",
}
COUNTS = {"train": 256, "test": 32}
QUERY_PREFIX = "BrowserOps-R37-query:"
ITEM_PREFIX = "BrowserOps-R37-item:"


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def frozen(path: Path, payload: bytes) -> str:
    """Allow an identical rebuild but never replace a previous selection."""
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError(f"conflicting output {path.name}")
    else:
        with path.open("xb") as stream:
            stream.write(payload)
    return digest(path)


def encode(obj: object) -> bytes:
    return (
        json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode()


def source(root: Path, name: str, download: bool) -> Path:
    dest = root / f"shopping_queries_dataset_{name}.parquet"
    sha = SOURCES[name]
    if not dest.exists() and download:
        url = f"{MEDIA}/shopping_queries_dataset/{dest.name}"
        with tempfile.TemporaryDirectory(dir=root) as folder:
            tmp = Path(folder) / dest.name
            with urllib.request.urlopen(url, timeout=180) as response, tmp.open("xb") as stream:
                while block := response.read(2**20):
                    stream.write(block)
            if digest(tmp) != sha:
                raise ValueError(f"download digest mismatch: {name}")
            dest.hardlink_to(tmp)
    if digest(dest) != sha:
        raise ValueError(f"input digest mismatch: {name}")
    return dest


def key(s: str) -> str:
    return hashlib.sha256(s.encode("ascii")).hexdigest()


def reserve(rows: list[tuple[str, int]]) -> dict:
    pools: dict[str, set[str]] = {split: set() for split in COUNTS}
    for split, uid in rows:
        if split not in pools or type(uid) is not int or uid < 0:
            raise ValueError("invalid split or query ID")
        pools[split].add(str(uid))
    if pools["train"] & pools["test"]:
        raise ValueError("query ID appears in both splits")
    reserved = {}
    for split, count in COUNTS.items():
        ids = sorted(pools[split], key=lambda uid: (key(QUERY_PREFIX + uid), uid))
        if len(ids) < count:
            raise ValueError("insufficient query pool")
        reserved[split] = ids[:count]
    return dict(
        source=ROOT,
        sha256=SOURCES,
        locale="us",
        small_version=1,
        query_order=f"ascending SHA256({QUERY_PREFIX}{{query_id}}), decimal ID, UTF-8",
        item_order=f"ascending SHA256({ITEM_PREFIX}{{query_id}}:{{product_id}}), UTF-8",
        pools={split: len(ids) for split, ids in pools.items()},
        ids=reserved,
    )


def lock(root: Path, db, examples: Path) -> dict:
    db.read_parquet(str(examples)).create_view("examples")
    rows = db.execute(
        """SELECT DISTINCT split, query_id FROM examples
           WHERE product_locale='us' AND small_version=1"""
    ).fetchall()
    reservation = reserve(rows)
    frozen(root / "reservation.json", encode(reservation))
    return reservation


def compact(value: str | None) -> str:
    return " ".join((value or "").split())


def render(ids: list[str], rows: list[tuple]) -> tuple[list[dict], dict]:
    """Keep every candidate. Reject missing data rather than sampling replacements."""
    grouped: dict[str, list[dict]] = {uid: [] for uid in ids}
    labels: dict[str, dict[str, str]] = {uid: {} for uid in ids}
    queries: dict[str, str] = {}
    for uid, query, pid, title, desc, bullets, brand, label in rows:
        uid = str(uid)
        if uid not in grouped or not compact(query) or queries.setdefault(uid, query) != query:
            raise ValueError("mismatched query")
        if not pid or pid in labels[uid] or not compact(title):
            raise ValueError("missing or duplicate product")
        if label not in {"E", "S", "C", "I"}:
            raise ValueError("invalid judgement")
        labels[uid][pid] = label
        description = compact(desc) or compact(bullets)
        grouped[uid].append(
            dict(
                id=pid,
                title=compact(title),
                description=description[:500],
                brand=compact(brand),
            )
        )
    result = []
    for uid in ids:
        if not grouped[uid]:
            raise ValueError("empty query group")
        prefix = f"{ITEM_PREFIX}{uid}:"
        items = sorted(grouped[uid], key=lambda row: (key(prefix + row["id"]), row["id"]))
        result.append(dict(id=uid, query=queries[uid], items=items))
    return result, labels


def materialize(db, products: Path, reservation: dict) -> dict:
    # LEFT JOIN keeps unmatched products for explicit rejection. Locale is
    # part of the catalogue key. Never filter, sort or limit by judgement.
    db.read_parquet(str(products)).create_view("products")
    db.execute(
        """CREATE TEMP TABLE selected AS
           SELECT query_id, query, product_id, esci_label, split FROM examples
           WHERE small_version=1 AND product_locale='us'
           AND query_id IN (SELECT unnest(?))""",
        [[int(uid) for ids in reservation["ids"].values() for uid in ids]],
    )
    rows = db.execute(
        """SELECT s.split, s.query_id, s.query, s.product_id, p.product_title,
                  p.product_description, p.product_bullet_point, p.product_brand, s.esci_label
           FROM selected s LEFT JOIN products p
           ON s.product_id=p.product_id AND p.product_locale='us'"""
    ).fetchall()
    panels = {}
    for split, ids in reservation["ids"].items():
        results = [row[1:] for row in rows if row[0] == split]
        panels[split] = render(ids, results)
    return panels


def save(root: Path, panels: dict, version: str) -> dict:
    summaries = {}
    catalogues = {}
    texts = {}
    hashes = {"reservation.json": digest(root / "reservation.json")}
    for split, (cases, labels) in panels.items():
        texts[split] = {compact(row["query"]).casefold() for row in cases}
        catalogues[split] = {item["id"] for row in cases for item in row["items"]}
        sizes = [len(row["items"]) for row in cases]
        summaries[split] = dict(
            groups=len(cases), pairs=sum(sizes), minimum=min(sizes), maximum=max(sizes)
        )
        hashes[f"{split}.jsonl"] = frozen(
            root / f"{split}.jsonl", b"".join(encode(case) for case in cases)
        )
        hashes[f"{split}-labels.json"] = frozen(root / f"{split}-labels.json", encode(labels))
    result = dict(
        duckdb=version,
        summaries=summaries,
        shared_product_ids=len(catalogues["train"] & catalogues["test"]),
        shared_normalized_queries=len(texts["train"] & texts["test"]),
        sha256=hashes,
    )
    frozen(root / "manifest.json", encode(result))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--reserve-only", action="store_true")
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    duckdb = importlib.import_module("duckdb")
    if duckdb.__version__ != "1.4.4":
        parser.error("install duckdb==1.4.4 in a separate preparation environment")
    root = args.destination
    root.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(":memory:", config={"threads": 2, "memory_limit": "1GB"}) as db:
        reservation = lock(root, db, source(root, "examples", args.download))
        print("Reservation SHA256", digest(root / "reservation.json"))
        if not args.reserve_only:
            panels = materialize(db, source(root, "products", args.download), reservation)
            print(json.dumps(save(root, panels, duckdb.__version__), indent=2))


if __name__ == "__main__":
    main()
