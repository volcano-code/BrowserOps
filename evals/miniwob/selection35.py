"""Post-run sensitivity of linked-product selection to relation evidence.

Fix the requests, model replies, candidates and prices in each completed R35 run.
This is an offline attribution only, never another attempt or a WebMall submission.
"""

from __future__ import annotations

from evals.miniwob import planning33, replay35


def compare(episode, references):
    verification = episode["verification"]
    if (
        episode["trace"][-1]["action"] != "submit"
        or not verification.get("facts")
        or verification.get("relation") not in ("compatible", "substitute", "same")
    ):
        return None
    offers = {
        f"r{i}": item
        for i, item in enumerate(
            (frame["item"] for frame in episode["trace"] if frame["action"] == "inspect"), 1
        )
    }
    checks = verification["checks"]
    replay35.check(offers.keys() == checks.keys(), "unaligned relation evidence")
    if offers:
        last = episode["decisions"][-1]
        replay35.check(
            last["stage"] == "review"
            and not last.get("error")
            and last["reply"].keys() == offers.keys(),
            "missing final proposal",
        )
        proposal = dict(last["reply"], mode=verification["plan"]["mode"])
    else:
        proposal = {}
    current = episode["operations"][-1]["args"][0]
    only_supported = {k: v for k, v in offers.items() if checks[k]["status"] == "supported"}

    def score(urls):
        replay35.check(set(urls) <= {v["url"] for v in offers.values()}, "unvisited item")
        return dict(
            correct=len(set(urls) & set(references)),
            wrong=len(set(urls) - set(references)),
            urls=urls,
        )

    return dict(
        relation=verification["relation"],
        model_only=score(planning33.reduce_offers(offers, proposal)),
        as_run=score(current),
        supported_only=score(planning33.reduce_offers(only_supported, proposal)),
    )
