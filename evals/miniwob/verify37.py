"""Recompute training and transfer metrics from frozen traces without inference."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from browserops_agent import trace
from evals.miniwob import external37, score37, shop37, train37, yield37
from evals.miniwob import panels37 as p

TRAIN = "d28037e25c906b54b2a1d686a222f111a327ec7861edc800efe76351a40c848d"
TRAIN_LABELS = "f10ed3b75b848dc40c91e3e529a6bb5764ec555eddad44957f14cedca7d58651"


def checked(file, expected):
    raw = file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"unregistered {file.name}")
    return raw


def rebuild(root):
    reports = {}
    for domain, weights in (("webmall", yield37.WEBMALL), ("esci", shop37.MODEL)):
        model = json.loads((root / "yield" / (domain + ".json")).read_text())
        audit = json.loads((root / "yield" / (domain + "-audit.json")).read_text())
        if domain == "esci":
            inputs = checked(root / "esci" / "train.jsonl", TRAIN)
            labels = json.loads(checked(root / "esci" / "train-labels.json", TRAIN_LABELS))
            rows = [json.loads(line) for line in inputs.splitlines()]
            samples = train37.esci_samples(rows, labels)
            if len(rows) != 256 or sum(r["gain"] for r in samples) / len(samples) != score37.PRIOR:
                raise ValueError("training prevalence changed")
        else:
            if audit["provenance"]["manifests"] != train37.SOURCES:
                raise ValueError("history provenance changed")
            samples = [
                {k: v for k, v in s.items() if k not in ("prediction", "prior", "fold")}
                for s in audit["scores"]
            ]
            if any(s["task"] in {c["task"] for *_, c in p.registry()} for s in samples):
                raise ValueError("WebMall task overlap")
        fitted, report = train37.train(samples, domain)
        if (
            fitted != model
            or model != weights
            or audit["ridge"] != train37.RIDGE
            or any(audit[k] != v for k, v in report.items())
        ):
            raise ValueError("cannot reproduce fitted parameters or folds")
        reports[domain] = audit["summary"]
    return reports


def audit(root: Path):
    data = root / "esci"
    training = rebuild(root)
    cases = external37.cases(data)
    labels = json.loads(checked(data / "test-labels.json", p.LABELS))
    trains = [json.loads(line) for line in (data / "train.jsonl").read_bytes().splitlines()]
    if {c["id"] for c in cases} & {c["id"] for c in trains} or (
        {c["query"].casefold() for c in cases} & {c["query"].casefold() for c in trains}
    ):
        raise ValueError("queries overlap")
    rows = []
    browsers = set()
    paths = set()
    totals = {}
    for engine in external37.ENGINES:
        counters = dict(input=0, output=0, calls=0, vectors=0, replays=0)
        for i, arm, case in external37.registry(data, engine):
            folder = external37.path(root, engine, i, arm)
            paths.add(folder)
            head, row, digest = external37.read(folder, case, arm, engine)
            if json.loads((folder / "repeat.json").read_text()) != dict(journal=digest, match=True):
                raise ValueError("missing independent browser replay")
            browsers.add(head["chromium"])
            counters["replays"] += 1
            counters["vectors"] += len(row["vectors"])
            counters["calls"] += 1
            response = row["response"]
            for k in ("input", "output"):
                counters[k] += response[k]
            brief = {
                k: row[k] for k in ("engine", "arm", "id", "visible", "ranked", "pick", "forecasts")
            }
            rows.append(
                dict(
                    **brief,
                    index=i,
                    input=response["input"],
                    output=response["output"],
                    journal=digest,
                    actions=len(row["steps"]),
                )
            )
        totals[engine] = counters
    if len(browsers) != 1 or any(
        {f.parent for f in (root / "external").rglob(name)} != paths
        for name in ("events.jsonl", "repeat.json")
    ):
        raise ValueError("unpaired browser or trials")
    result = score37.evaluate(rows, labels, cases)
    return dict(**result, chromium=browsers.pop(), training=training, totals=totals)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--verify", action="store_true")
    args = cli.parse_args()
    report = audit(args.root)
    dest = args.root / "external.json"
    if args.verify:
        if report != json.loads(dest.read_text()):
            raise ValueError("changed scorecard")
    else:
        if dest.exists():
            raise FileExistsError(dest)
        trace.write_json(dest, report)
    print(len(report["rows"]), report["totals"])


if __name__ == "__main__":
    main()
