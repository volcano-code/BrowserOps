"""Second WDC panel, sampled without replacement from the original hash order.

Use `python -m evals.miniwob.next38 SOURCE_ZIP OUTPUT/extra` with the original
sealed panel at OUTPUT/wdc. All 1,000 catalogue offers remain searchable.
"""

from __future__ import annotations

import argparse
import json
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from evals.miniwob import native35
from evals.miniwob import wdc38 as w

TASKS_SHA = "4f80b8479ce83eb3563ce04315982eba1de5861c60dbd1f33a2efd1fe7531050"
GOLD_SHA = "4705b8332786b07c7305fc1df82e5abad95cb7ab443809aa22052711eb7cca89"
FILES = {"tasks.json": TASKS_SHA, "gold.json": GOLD_SHA}


def _pairs(tasks, gold):
    if len(tasks) != 4 or {t["id"] for t in tasks} != set(gold):
        raise ValueError("invalid WDC assignment")
    seen = set()
    for shop, task in enumerate(tasks, 1):
        refs = native35.references(task["goal"])
        answers = gold[task["id"]]
        if (
            len(refs) != 1
            or len(answers) != 1
            or not refs[0].startswith(w.SHOPS[shop] + "/")
            or answers[0].startswith(w.SHOPS[shop] + "/")
            or answers[0] in task["goal"]
        ):
            raise ValueError("expected one cross-store counterpart")
        seen.update([refs[0], answers[0]])
    if len(seen) != 8:
        raise ValueError("duplicate WDC pair")
    return seen


def sample(rows, first, labels):
    """Remove whole entities, then reuse the frozen per-shop draw and prompt."""
    previous, gold, count = w._sample(rows)
    if previous != first or gold != labels:
        raise ValueError("primary WDC draw changed")
    excluded = _pairs(first, labels)
    taken = {r["cluster_id"] for r in rows if w._url(r["id"]) in excluded}
    remaining = [r for r in rows if r["cluster_id"] not in taken]
    if len(taken) != 4 or len(remaining) != len(rows) - 8:
        raise ValueError("old WDC entities are not distinct")
    panel, answers, available = w._sample(remaining)
    tasks, gold = [], {}
    for i, task in enumerate(panel, 5):
        uid = f"w{i:02d}"
        tasks.append(dict(task, id=uid))
        gold[uid] = answers[task["id"]]
    if count - available != 4 or excluded & _pairs(tasks, gold):
        raise ValueError("overlapping WDC panels")
    return tasks, gold


def _checked(data, name):
    if w._digest(data) != FILES[name]:
        raise ValueError("unrecognized second WDC panel")
    return data


def build(source: Path, path: Path):
    raw = source.read_bytes()
    if w._digest(raw) != w.ZIP_SHA:
        raise ValueError("unexpected WDC archive")
    with ZipFile(BytesIO(raw)) as archive:
        if w._digest(archive.read(w.SPLIT)) != w.MEMBER_SHA:
            raise ValueError("unexpected WDC split")
        rows = w._rows(archive, w.SPLIT)
    root = path.parent / "wdc"
    first, labels = w.load(root)
    if w._products(rows) != w._catalogue(root):
        raise ValueError("catalogue changed")
    tasks, gold = sample(rows, first, labels)
    results = {"tasks.json": tasks, "gold.json": gold}
    frozen = {name: _checked(w._encode(data), name) for name, data in results.items()}
    path.mkdir(exist_ok=True, parents=True)
    for name, data in frozen.items():
        file = path / name
        if file.exists():
            _checked(file.read_bytes(), name)
        else:
            file.write_bytes(data)
    return FILES.copy()


def load(path: Path):
    first, labels = w.load(path.parent / "wdc")
    tasks = json.loads(_checked((path / "tasks.json").read_bytes(), "tasks.json"))
    gold = json.loads(_checked((path / "gold.json").read_bytes(), "gold.json"))
    if _pairs(tasks, gold) & _pairs(first, labels):
        raise ValueError("overlapping WDC panels")
    return tasks, gold


class Session(w.Session):
    """Change only task binding. The routes, tools, scoring and catalogue are identical."""

    def __init__(self, path: Path, case: dict, answers: list):
        tasks, gold = load(path)
        if case not in tasks or answers != gold[case["id"]]:
            raise ValueError("unbound second WDC case")
        catalogue = w._catalogue(path.parent / "wdc")
        if not _pairs(tasks, gold) <= catalogue.keys():
            raise ValueError("missing WDC listing")
        self.goal = case["goal"]
        self.storefront = w.Storefront(catalogue)
        self._grader = w._Grader(answers)
        self._evidence = None
        self._stack = ExitStack()
        self._results = {}
        self._metrics = {}
        self.trace = []
        self._searched = []
        self._visited = []
        self._next = {}
        self._queries = {}
        self._pages = set()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("destination", type=Path)
    args = cli.parse_args()
    print(json.dumps(build(args.source, args.destination), indent=2))


if __name__ == "__main__":
    main()
