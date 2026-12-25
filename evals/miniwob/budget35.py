"""Supplementary price guard for R35. The four frozen evaluation arms stay unchanged."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from evals.miniwob import constraints34, panels35, planning35, recovery34, research31


def limits(goal):
    task = recovery34.isolate(research31.brief(goal))
    return list(constraints34._budget(constraints34._norm(task)))


def filter_prices(bounds, prices, verdict):
    """Reject unverifiable prices only when an explicit per-item bound applies."""
    revised = verdict.copy()
    reasons = {}
    if bounds:
        if set(prices) != set(verdict):
            raise ValueError("unbound price evidence")
        for key, raw in prices.items():
            try:
                price = Decimal(str(raw))
            except InvalidOperation:
                price = Decimal("NaN")
            if not price.is_finite() or price < 0:
                reasons[key] = "invalid_price"
            elif not all(op(price, limit) for op, limit in bounds):
                reasons[key] = "price_bound"
            else:
                continue
            revised[key] = "-"
    return revised, reasons


def research(goal, browser, ask, log):
    """Apply the price filter *before* comparing eligible offers or resolving ties."""
    bounds = limits(goal)
    log["price_guard"] = {}

    def checked(request, stage, at, feedback):
        reply = ask(request, stage, at, feedback)
        if stage != "review" or not bounds:
            return reply
        observed = json.loads(request.messages[-1]["content"])["observed"]
        prices = {k: v[1] for k, v in observed.items()}
        revised, log["price_guard"] = filter_prices(bounds, prices, reply)
        return revised

    return planning35.research(goal, panels35.NEW, browser, checked, log)
