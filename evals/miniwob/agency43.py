"""A matched controller that changes only the final set, after the R42 review."""

from __future__ import annotations

from urllib.parse import urlsplit

from browserops_agent import strategy43
from evals.miniwob import agency42, research31, run43


class Finalizer:
    def __init__(self, browser, log, arm, task):
        self.browser = browser
        self.log = log
        self.arm = arm
        self.task = task
        self.opened = []
        self.ref = None

    def __getattr__(self, name):
        return getattr(self.browser, name)

    def reference(self, url):
        self.ref = self.browser.reference(url)
        return self.ref

    def inspect(self, shop, index):
        item = self.browser.inspect(shop, index)
        self.opened.append(item)
        return item

    def submit(self, urls):
        if not self.ref:
            raise ValueError("missing reference")
        source = urlsplit(self.ref["url"]).netloc
        seen = [item["url"] for item in self.opened]
        if len(seen) != len(set(seen)) or any(urlsplit(u).netloc == source for u in seen):
            raise ValueError("invalid inspected URLs")
        rows = strategy43.evidence(self.ref["title"], self.opened, self.log)
        original = strategy43.choose(rows, "review")
        if urls != [seen[i] for i in original]:
            raise ValueError("inconsistent review")
        pref = "balanced" if self.arm == run43.BALANCED else strategy43.objective(self.task)
        decision = strategy43.select(
            rows,
            pref,
            strategy43.load(),
            fixed=self.arm == run43.FIXED,
            rescue=self.arm != run43.STRICT,
        )
        picks = decision["selected"]
        self.log.update(
            controller=run43.NEW,
            task_policy=dict(**decision, original=original),
            decisions_by_offer={
                f"r{i + 1}": "accepted" if i in picks else "review" for i in range(len(rows))
            },
        )
        for i, row in enumerate(rows):
            self.log["checks"][f"r{i + 1}"].update(strong=row["strong"], conflict=row["conflict"])
        return self.browser.submit([seen[i] for i in picks])


def research(goal, arm, browser, ask, log):
    if arm not in run43.ARMS[1:]:
        raise ValueError("unknown task policy")
    task = research31.brief(goal)
    if agency42.supports(task):
        browser = Finalizer(browser, log, arm, task)
    return agency42.research(goal, run43.OLD, browser, ask, log)
