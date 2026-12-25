"""Fixed prior from fit39. Apply a separate observed-coverage gate at runtime."""

from evals.miniwob import value38

MODEL: dict = {
    "conversion": {"next_page": 0.3298245614, "retry": 0.3859649123},
    "discovery": {
        "domain": "webmall",
        "intercept": -3.3060309269,
        "threshold": 0.0445026178,
        "weights": {
            "empty": 0.407840546,
            "length": -0.1213269602,
            "numeric": -0.0867509926,
            "page": 0.4163559754,
            "relax": 0.1820877738,
        },
    },
    "effective_n": {"next_page": 15, "retry": 18},
    "wrong": {
        "domain": "webmall",
        "intercept": -1.8509569358,
        "threshold": 0.0445026178,
        "weights": {
            "empty": -0.796369182,
            "length": -0.8565642207,
            "numeric": -0.8750867971,
            "page": -0.8611596443,
            "relax": 0.4498340468,
        },
    },
}


def forecast(history, site, term, move, has_next, remaining, *, covered, precise, anchored) -> dict:
    """Rank only admissible probes. Keep the empirical prior separate from policy preferences."""
    result: dict = value38.forecast(history, site, term, move, has_next, remaining, model=MODEL)
    result["prior_allow"] = result["allow"]
    if not result["admissible"]:
        return result
    if covered and precise and move != "next_page":
        result.update(allow=False, reasons=["already_covered"])
    elif move == "retry" and precise and not anchored:
        result.update(allow=False, reasons=["lost_anchor"])
    elif move == "next_page" and not covered and not anchored:
        result.update(allow=False, reasons=["low_relevance_page"])
    return result
