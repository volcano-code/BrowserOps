"""Post-hoc R31 comparator on all twelve frozen post-repair cases."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit30,
    audit32,
    blind32,
    checkpost32,
    panels32,
    replay32,
    run,
    run29,
    run32,
)


@contextmanager
def registration():
    """Use the original R31 path, adding the blind panel to this process only."""
    sources = run32.sources

    def pinned(panel, arm):
        return {**sources(panel, arm), **run29.hashes("blind32.py", "baseline32.py")}

    with (
        patch.object(panels32, "CASES", {**panels32.CASES, "blind": blind32.CASES}),
        patch.object(panels32, "ARMS", {"blind": (panels32.OLD,)}),
        patch.object(run32, "sources", pinned),
    ):
        yield


def load(path: Path):
    with registration():
        return replay32.load(path)


def summary(root: Path):
    base = root / "post" / "blind"
    h, rows, proofs = load(base / panels32.OLD)
    primary, _ = blind32.summary(root)
    cases = primary["panels"]["blind"]["cases"]
    with blind32.registration():
        ref = checkpost32.read(base / panels32.MAIN)[0]
    for key in ("digest", "model", "ollama", "chromium", "cases", "limit", "html_sha256"):
        replay32.check(h[key] == ref[key], "unmatched " + key)
    raw, scores = [], []
    for c, row, proof in zip(cases, rows, proofs, strict=True):
        score = audit32.summaries(row, proof, False)
        c["arms"][panels32.OLD] = score
        scores.append(score)
        raw.append(
            dict(
                arm=panels32.OLD,
                task=c["task"],
                seed=c["seed"],
                raw_reward=row["raw_reward"],
                **score,
            )
        )
    pairs = [audit30.paired(cases, panels32.OLD, arm) for arm in blind32.ARMS]
    return dict(additional=audit32.aggregate(scores), pairs=pairs, cases=cases), raw


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--root", type=Path)
    cli.add_argument("--replay", action="store_true")
    args = cli.parse_args()
    if args.root:
        path = args.directory / "post" / "blind" / panels32.OLD
        with registration(), gateway.without_model_api_key():
            if args.replay:
                replay32.replay(args.root, path)
            else:
                with patch.object(run, "BASE", run32.address(panels32.LARGE)):
                    run32.execute(args.root, path, "blind", panels32.OLD, panels32.LARGE)
    elif args.replay:
        cli.error("replay needs a MiniWoB++ checkout")
    else:
        output, csv = args.directory / "baseline.json", args.directory / "追加基线逐题.csv"
        if output.exists() or csv.exists():
            cli.error("select an unused destination")
        data, rows = summary(args.directory)
        trace.write_json(output, data)
        audit32.export(csv, rows)
        print(data["additional"])


if __name__ == "__main__":
    main()
