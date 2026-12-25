"""Source adapter for a user question. Does not load any task set or scoring key."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import signal
import sys
from pathlib import Path

from browserops_agent import execution, gateway, market, trace
from evals.miniwob import (
    agency38,
    agency39,
    ask38,
    intent41,
    local38,
    native35,
    panel39,
    rank37,
    replay38,
    run,
    run38,
    run39,
    run40,
    run41,
    run42,
    run43,
)

POLICIES = {
    run43.NEW: run43.policy(run43.NEW),
    run42.NEW: run42.policy(run42.NEW),
    intent41.NAME: intent41.research,
    run41.NEW: run41.policy(run41.NEW),
    **{arm: run40.policy(arm) for arm in run40.ARMS[1:]},
    agency39.NEW: agency39.research,
    **dict.fromkeys(panel39.CONTROLS, agency38.research),
}


class Session(ask38.Session):
    def __init__(self, root, question, emit):
        self.emit = emit
        super().__init__(root, question)

    def _record(self, action, **data):
        super()._record(action, **data)
        self.emit(market.observation(action, self.trace[-1], len(self.trace) - 1))


def answer(question, arm, directory, emit, *, checkpoint=None):
    question = ask38.user_request(question)
    if arm not in POLICIES:
        raise ValueError("unsupported policy")
    directory = Path(directory).resolve()
    root = Path(os.environ["BROWSEROPS_WEBMALL_ROOT"])
    state = checkpoint or directory.with_name(directory.name + ".sqlite")
    if directory.exists() and not state.exists():
        raise FileExistsError(directory)

    def sources():
        if arm == run43.NEW:
            bound = run43.sources(arm)
        elif arm == run42.NEW:
            bound = run42.sources(arm)
        elif arm == intent41.NAME:
            bound = intent41.sources()
        elif arm == run41.NEW:
            bound = run41.sources(arm)
        else:
            bound = run40.sources(arm if arm in run40.ARMS else run40.OLD)
        return {
            **bound,
            "market.py": run40.p.sha(Path(market.__file__)),
            "shop39.py": run40.p.sha(Path(__file__)),
            "ask38.py": run40.p.sha(Path(ask38.__file__)),
        }

    with gateway.without_model_api_key():
        client = local38.Local()
        try:
            header = dict(
                mode="ungraded",
                arm=arm,
                question=question,
                engine=client.check(),
                files=sources(),
                chromium=run.preflight(),
            )
            with execution.checkpoint(state, header) as journal:
                if directory.exists() and run38.read(directory)[0] != header:
                    raise ValueError("destination mismatch")
                restored = journal.db.execute("SELECT count(*) FROM decision").fetchone()[0]
                row, receipt = market.execute(
                    session=Session(root, question, emit),
                    policy=POLICIES[arm],
                    arm=arm,
                    model=client,
                    browser_factory=native35.Browser,
                    capture=rank37.capture,
                    emit=emit,
                    journal=journal,
                    signature=local38.signature,
                    replay=replay38.Decisions,
                )
                if header["engine"] != client.check() or header["files"] != sources():
                    raise ValueError("changed runtime")
                if not directory.exists():
                    run39.seal(directory, header, row)
                _, saved, _ = run38.read(directory)
                if saved != row or market.verify_delivery(saved) != receipt["offers"]:
                    raise ValueError("receipt mismatch")
                receipt["restored_decisions"] = restored
                trace.write_json(directory / "receipt.json", receipt)
                return receipt
        finally:
            client.client.close()


def supervise(pid):
    # Linux loopback service only. Close the launch race if the server already exited.
    if (
        not sys.platform.startswith("linux")
        or ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0
        or os.getppid() != pid
    ):
        raise RuntimeError("supervisor unavailable")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--arm", choices=POLICIES, default=agency39.NEW)
    cli.add_argument("--question", help="English product request. Defaults to stdin.")
    cli.add_argument("--checkpoint", type=Path)
    cli.add_argument("--supervisor", type=int)
    args = cli.parse_args()
    if args.supervisor is not None:
        supervise(args.supervisor)

    def send(event):
        print(json.dumps(event, ensure_ascii=False, allow_nan=False), flush=True)

    question = args.question if args.question is not None else sys.stdin.read(1201)
    result = answer(question, args.arm, args.directory, send, checkpoint=args.checkpoint)
    send(dict(kind="receipt", result=result))


if __name__ == "__main__":
    main()
