"""Dispatch by obligation and observed evidence. Preserve ambiguous candidates for one review."""

from __future__ import annotations

import re
from types import SimpleNamespace

from browserops_agent import precision
from browserops_agent import product_evidence as evidence
from browserops_agent import routing41 as route
from evals.miniwob import (
    agency38,
    agency39,
    agency40,
    evidence38,
    native35,
    planning35,
    recovery34,
    research31,
    roles35,
    semantics36,
)
from evals.miniwob.run41 import FIXED, NEW, PLAIN


def collect_groups(spec, browser, log):
    # Cover both codes in every shop before allocating any budget to individual details.
    cards = {}
    history = []
    for code in spec.codes:
        for shop in ("1", "2", "3", "4"):
            log["primary"].append(code)
            agency38.observe(browser, shop, code, False, log, history, cards)
    return list(cards.values())


def proof(task, spec, item):
    # Literal requests require token boundaries, unlike the search normalizer.
    if "token" in task.casefold() or "stand-alone" in task.casefold():
        return any(
            re.search(r"(?<!\w)" + re.escape(c) + r"(?!\w)", evidence.norm(item["title"]))
            for c in spec.codes
        )
    return True


def submit(task, spec, context, offers, log, browser, ask):
    path = log["route"]
    checks = log["checks"]
    usable = {
        k: x
        for k, x in offers.items()
        if not checks[k]["conflicts"] and not checks[k]["required_missing"]
    }
    actions = {}
    log["eligible"] = list(usable)
    if path == "title" and any(checks[k]["missing"] and not checks[k]["support"] for k in usable):
        path = "semantic"
        log.update(route=path, route_reason="missing_support")
    if path == "per_model":
        groups = route.price_groups(spec.codes, usable)
        log["price_groups"] = groups
        log["unresolved_groups"] = [g for g, v in groups.items() if not v]
        urls = [usable[k]["url"] for group in groups.values() for k in group]
    elif path == "title":
        votes = dict.fromkeys(usable, "+")
        urls, summary = semantics36.resolve(task, log["plan"]["mode"], usable, votes, checks)
        log.update(summary, votes=votes)
    else:
        proposal = SimpleNamespace(used=browser.used, submit=lambda urls: urls)
        urls = agency39.review(task, spec, context, offers, log, proposal, ask)
    for k, item in offers.items():
        if k not in usable:
            actions[k] = "constraint"
        elif item["url"] in urls:
            actions[k] = "accepted"
        elif path in ("per_model", "title") or log.get("challenge", {}).get(k) == "eligible":
            actions[k] = "price_or_group"
        else:
            actions[k] = "review"
    log["decisions_by_offer"] = actions
    if len(urls) != len(set(urls)) or not set(urls) <= {i["url"] for i in usable.values()}:
        raise ValueError("unsupported offer set")
    return browser.submit(urls)


def research(goal, arm, browser, ask, log):
    if arm not in (NEW, FIXED, PLAIN):
        raise ValueError("unknown policy")
    if re.search(
        r"\b(?:only|solely) (?:the )?product titles? and (?:listed )?prices?\b", goal, re.I
    ):
        browser = evidence38.TitleView(browser)
    task = recovery34.isolate(research31.brief(goal))
    refs = [browser.reference(url) for url in native35.references(goal)[:2]]
    context = [
        dict(
            title=r["title"][:215],
            description=r.get("description", "")[:250],
            price=r["price"],
            attributes=planning35.fact_view(r),
        )
        for r in refs
    ]
    plan = agency39.plan_purchase(task, context, browser, ask)
    spec = route.requirements(
        task, evidence.parse(task, plan["relation"], [r["title"] for r in refs])
    )
    path, why = route.choose(task, spec, fixed=arm == FIXED)
    guard = arm != PLAIN and spec.relation == "same" and len(refs) == 1
    log["suggested_mode"] = plan["mode"]
    plan["mode"] = (
        "lowest_per_group" if path == "per_model" else semantics36.decide_mode(task, plan["mode"])
    )
    if path == "title" and plan["mode"] == "lowest_per_group":
        path, why = "semantic", "unresolved_groups"
    log.update(
        plan=plan,
        relation=spec.relation,
        requirements=spec.record(),
        route=path,
        route_reason=why,
        guard=guard,
        routes=agency39.routes(task, spec, refs, plan),
        checks={},
        attributes={},
        steps=[],
        forecasts=[],
        primary=[],
        alternatives=[],
        facts=[roles35.details(r) for r in refs],
        matches={},
    )
    if path == "per_model":
        pool = collect_groups(spec, browser, log)
    else:
        pool = agency39.collect(task, spec, context, refs, arm, browser, ask, log)
    log["observed"] = len(pool)
    log["screen"] = []
    filtered = []
    for c in pool:
        verdict = agency39.check_card(spec, refs, precision.product_view(spec, c))
        if guard:
            verdict = route.relax(verdict, route.features(refs[0]["title"], c["title"]))
        log["screen"].append(dict(url=c["url"], **verdict))
        if verdict["admissible"]:
            filtered.append(c)
    selected = agency38.shortlist(task, context, filtered, log, browser, ask)
    selected = agency40.expand(spec, refs, filtered, selected, log, browser)
    log["inspection_order"] = [c["url"] for c in selected]
    offers = {}
    for i, card in enumerate(selected, 1):
        item = browser.inspect(int(card["site"]), card["slot"])
        if item["url"] != card["url"]:
            raise ValueError("listing changed")
        key = f"r{i}"
        offers[key] = dict(item, store=card["site"])
        check: dict = agency39.assess(task, spec, refs, precision.product_view(spec, item))
        if guard:
            match = route.features(refs[0]["title"], item["title"])
            log["matches"][key] = match
            check = route.relax(check, match)
            # A generic inferred host category alone should not outweigh direct product evidence.
            if match["inspect"] and not match["conflicts"]:
                check["conflicts"] = [v for v in check["conflicts"] if not v.startswith("kind ")]
            check["conflicts"].extend(match["conflicts"])
        if path in ("title", "per_model") and not proof(task, spec, item):
            check["conflicts"].append("literal identifier boundary")
        check["status"] = (
            "conflict" if check["conflicts"] else "unknown" if check["missing"] else "supported"
        )
        log["checks"][key] = check
        log["attributes"][key] = roles35.details(item)
        step = log["steps"][card["step"]]
        step["keys"].append(key)
        step["opened"] += 1
        step["added"] += int(check["status"] == "supported")
    return submit(task, spec, context, offers, log, browser, ask)
