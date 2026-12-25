"""Share byte-identical model and embedding evidence, execute each arm in a fresh browser."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from evals.miniwob import run43 as r


def paired(root, group, c, g, client, engine, chrome):
    base = root / "runs" / c["id"]
    header, original, digest, _ = r.confirmed(base / r.OLD, group, c, g)
    r.check(header == r.header(group, c, r.OLD, engine, chrome, ""), "parent drift")

    def capture(vectors):
        vectors.update(original["vectors"])
        return r.rank37.capture(vectors, replay=True)

    for arm in r.ARMS[1:]:
        folder = base / arm
        r.reserve(root)
        if not folder.exists():
            head = r.header(group, c, arm, engine, chrome, digest)
            with r.execution.checkpoint(folder.with_suffix(".sqlite"), head) as journal:
                row: dict = r.execution.episode(
                    session=r.session(root, c, g),
                    policy=r.policy(arm),
                    arm=arm,
                    model=client,
                    browser_factory=r.native35.Browser,
                    capture=capture,
                    parent=original["decisions"],
                    journal=journal,
                    signature=r.local38.signature,
                    replay=r.replay38.Decisions,
                )
                r.check(all(t["shared"] for t in row["decisions"]), "new inference")
                r.check(
                    head["files"] == r.sources(arm) and engine == client.check(), "runtime drift"
                )
                r.verify(row, arm, original["decisions"])
                r.run39.seal(folder, head, row)
        r.trial(root, group, c, g, arm, engine, chrome, client)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--wait", type=int, default=0, help="seconds to await each parent")
    args = parser.parse_args()
    with r.gateway.without_model_api_key():
        client = r.local38.Local()
        try:
            engine = client.check()
            chrome = r.run.preflight()
            for group, c, g in r.assignments(args.root):
                deadline = time.monotonic() + args.wait
                while not (args.root / "runs" / c["id"] / r.OLD / "replay.json").is_file():
                    if time.monotonic() >= deadline:
                        raise TimeoutError(c["id"])
                    time.sleep(2)
                paired(args.root, group, c, g, client, engine, chrome)
        finally:
            client.client.close()


if __name__ == "__main__":
    main()
