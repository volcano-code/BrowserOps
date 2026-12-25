"""Post-study variant. Preserve corroborated eligible votes outside the leading group."""

from __future__ import annotations

from browserops_agent import strategy43
from evals.miniwob import agency43, run43

NAME = "repair43"


def protect(rows, selected, preference):
    floor = strategy43.RULES["recover"][0] if preference == "recall" else 0.5
    return sorted(
        set(selected)
        | {
            i
            for i, x in enumerate(rows)
            if x["vote"] == "eligible" and x["score"] >= floor and not x["conflict"]
        }
    )


class Preserve:
    def __init__(self, browser, log):
        self.browser = browser
        self.log = log
        self.urls = []

    def __getattr__(self, key):
        return getattr(self.browser, key)

    def inspect(self, shop, index):
        item = self.browser.inspect(shop, index)
        self.urls.append(item["url"])
        return item

    def submit(self, urls):
        if self.log.get("controller") != run43.NEW:
            return self.browser.submit(urls)
        policy = self.log["task_policy"]
        prior = policy["selected"]
        if [self.urls[i] for i in prior] != urls:
            raise ValueError("unbound final set")
        rows = []
        for i in range(len(self.urls)):
            k = f"r{i + 1}"
            check = self.log["checks"][k]
            rows.append(
                dict(
                    vote=self.log["challenge"].get(k, "accept"),
                    conflict=check["conflict"],
                    score=check["probability"],
                )
            )
        chosen = protect(rows, prior, policy["preference"])
        policy.update(before_protection=prior, selected=chosen)
        for i in chosen:
            self.log["decisions_by_offer"][f"r{i + 1}"] = "accepted"
        self.log["protection"] = NAME
        return self.browser.submit([self.urls[i] for i in chosen])


def research(goal, arm, browser, ask, log):
    if arm != NAME:
        raise ValueError("unknown correction")
    return agency43.research(goal, run43.NEW, Preserve(browser, log), ask, log)
