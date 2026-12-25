"""Estimate the downstream value of the next visible WebMall probe.

The targets are observational, not treatment effects. Slopes and conversion
rates are fitted offline (fit38). No task identity or answer is a feature.
"""

from __future__ import annotations

import math

from evals.miniwob import yield37

# A novel right URL is worth 0.1 if not submitted, 1 if later submitted.
# Charges use the worst case for navigation, not the latency of an LLM call.
CREDIT = 0.1
WRONG = 0.2
PER_ACTION = 0.0025
OPTIMISM = 1.0
COST = {"next_page": 2, "retry": 3}
MODEL: dict = {
    "conversion": {"next_page": 0.2901960784, "retry": 0.2720588235},
    "discovery": {
        "domain": "webmall",
        "intercept": -3.2481064018,
        "threshold": 0.0447761194,
        "weights": {
            "empty": 0.1737801825,
            "length": -0.0283549652,
            "numeric": -0.2905813833,
            "page": 0.5843429095,
            "relax": 0.2917842759,
        },
    },
    "effective_n": {"next_page": 15, "retry": 16},
    "wrong": {
        "domain": "webmall",
        "intercept": -1.9457419365,
        "threshold": 0.0447761194,
        "weights": {
            "empty": -0.899083502,
            "length": -0.9144437616,
            "numeric": -0.7350562956,
            "page": -0.5981603483,
            "relax": 0.5485695568,
        },
    },
}


def utility(model, features):
    """Factor the rare positive target so submission implies discovery."""
    move = "next_page" if features["page"] else "retry"
    discover = yield37.predict(model["discovery"], features)
    risk = yield37.predict(model["wrong"], features)
    rate = model["conversion"][move]
    if not 0 <= rate <= 1:
        raise ValueError("invalid conversion")
    contribution = round(discover * rate, 10)
    # One posterior SD as an exploration allowance for sparse labels. This
    # quantifies only conditional conversion uncertainty, not total error.
    size = model["effective_n"][move]
    if size <= 0 or not math.isfinite(size):
        raise ValueError("invalid effective size")
    sd = math.sqrt(rate * (1 - rate) / (size + 1))
    bonus = round((1 - CREDIT) * discover * min(1 - rate, sd * OPTIMISM), 10)
    expected = round(CREDIT * discover + (1 - CREDIT) * contribution - WRONG * risk, 10)
    return dict(
        expected=expected,
        bonus=bonus,
        discovery=discover,
        contribution=contribution,
        risk=risk,
        value=round(expected + bonus, 10),
        cost=PER_ACTION * COST[move],
    )


def forecast(history, site, probe, move, has_next, remaining, *, model=None):
    """Reserve a detail visit after the probe. The caller reserves stores and form."""

    def reject(reason):
        return dict(
            allow=False,
            admissible=False,
            reasons=[reason],
            features={},
            value=0.0,
            threshold=None,
            cost=None,
            discovery=None,
            expected=None,
            bonus=None,
            contribution=None,
            risk=None,
        )

    if (
        type(remaining) is not int
        or remaining < 0
        or type(has_next) is not bool
        or str(site) not in ("1", "2", "3", "4")
        or not isinstance(probe, str)
        or not probe.isprintable()
        or len(probe) > 160
    ):
        return reject("invalid_probe")
    # Reuse only the structural guardrails of R37. Its statistical threshold
    # never influences the decision. Repeated paging is allowed only if the
    # browser has another page and the query has not changed.
    checked = yield37.forecast(history, site, probe, move, has_next, remaining)
    if not checked["features"]:
        return reject(checked["reasons"][0])
    x = checked["features"]
    out = utility(MODEL if model is None else model, x)
    allow = out["value"] > out["cost"]
    return dict(
        **out,
        features=x,
        admissible=True,
        threshold=out["cost"],
        allow=allow,
        reasons=[
            "insufficient_net_value"
            if not allow
            else "exploration"
            if out["expected"] <= out["cost"]
            else "positive_net_value"
        ],
    )
