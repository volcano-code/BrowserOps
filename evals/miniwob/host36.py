"""Separate evaluation-only task setup from the R35 and R36 planner interfaces."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path

from evals.miniwob import catalog31, extension36, native32, native35, panels36


def tasks(root: Path):
    official = catalog31.tasks(root)
    panels36.check_upstream(official)
    derived = extension36.cases(root)
    if (
        set(derived) != {r["task"] for r in panels36.CASES["extension"]}
        or official.keys() & derived.keys()
    ):
        raise ValueError("supplementary assignment")
    return {**official, **derived}


class Session(native35.Session):
    """Same browser, submission form and original string grader for both panels."""

    def __init__(self, root: Path, task: str, *, evidence: Path | None = None):
        if not task.startswith("Extension36_"):
            super().__init__(root, task, evidence=evidence)
            return
        # The original initializer assumes an upstream task ID. Keep its native
        # browser and scoring methods while binding an independent goal at reset.
        spec = extension36.cases(root)[task]
        self.goal = native32.local(spec["goal"])
        self._grader = native32.Grader(root, [native32.local(u) for u in spec["answers"]])
        self._form = catalog31.frontend(root).encode()
        self._evidence = evidence
        self._stack = ExitStack()
        self._results = {}
        self._metrics = {}
        self.trace = []
        self._searched = []
        self._visited = []
        self._next = {}
        self._queries = {}
        self._pages = set()
