"""Cache label-free BGE vectors for a second, retrieval-only ESCI experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from evals.miniwob import rank37, run29


def fingerprint(raw):
    return hashlib.sha256(raw).hexdigest()


def cache(root: Path, split: str, *, offline=False):
    if split not in ("train", "confirm"):
        raise ValueError("unregistered split")
    source = root / ("esci/train.jsonl" if split == "train" else "confirm/test.jsonl")
    raw = source.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    if len(rows) != (256 if split == "train" else 128):
        raise ValueError("unexpected group count")
    directory = root / "rank-vectors" / split
    if not offline:
        directory.mkdir(exist_ok=True, parents=True)
    signature = dict(
        input=fingerprint(raw), weights=rank37.DIGEST, files=run29.hashes("rank37.py", "cache37.py")
    )
    result = []
    for i, case in enumerate(rows, 1):
        path = directory / f"{i}.json"
        stored = path.exists()
        if offline and not stored:
            raise ValueError("missing frozen vectors")
        values: dict = {}
        if stored:
            envelope = json.loads(path.read_text())
            if envelope["source"] != signature or envelope["id"] != case["id"]:
                raise ValueError("unbound cached values")
            values = envelope["vectors"]
        with rank37.capture(values, replay=stored):
            scores = rank37.rank(case["query"], case["items"])
        if not stored:
            with path.open("x") as stream:
                json.dump(dict(source=signature, id=case["id"], vectors=values), stream)
        result.append((case, scores, len(values)))
        if i % 16 == 0 and not offline:
            print(split, i, flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("split", choices=("train", "confirm"))
    args = parser.parse_args()
    cache(args.root, args.split)


if __name__ == "__main__":
    main()
