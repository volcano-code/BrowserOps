"""R34 shopping control. No benchmark metadata or reference sets enter this module."""

from __future__ import annotations

import re

from evals.miniwob import constraints34, gate34, research31
from evals.miniwob import panels34 as p
from evals.miniwob import planning33 as base

PLAN = (
    " Separate the item to buy from any device it must work with. Search for the item, "
    "not the device. Never choose just one variant for 'all' or 'each'. Keep attributes, "
    "alternatives and exclusions in criteria rather than stuffing them into the query. "
    "Make the backup a shorter subset of the primary phrase."
)
CHECK = (
    " Decide eligibility BEFORE price. Keep all eligible offers even if another shop is "
    "cheaper. Equal titles from multiple shops are separate offers. Do not infer unshown "
    "technical specifications. For substitutes and accessories distinguish the target "
    "from the product mentioned as context."
)
_GROUP = re.compile(
    r"\b(?:each|every|per)\s+(?:storage\s+)?(?:size|capacity|variant|version|colour|color)"
    r"\s+of\s+(?:the\s+)?([^,.;?!]+)",
    re.I,
)
_MEASURE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:[kmgt]b|[mgk]?hz|mp|mah|mm|cm|watts?|meters?|metres?)\b", re.I
)


def queries(task, init):
    """Protect an explicit product family from an invented example size or spec."""
    primary = base.clean(init["query"])
    fallback = base.clean(init["backup"])
    anchor = ""
    match = _GROUP.search(task)
    if match and 1 < len(match[1].split()) <= 5 and len(match[1]) <= 64:
        anchor = base.clean(match[1])
        primary = anchor
    else:
        # Size spelling varies between sellers. Retain the original constraint for
        # selection and verification even when it is unnecessary for retrieval.
        shorter = base.clean(_MEASURE.sub(" ", primary))
        if 2 <= len(shorter.split()) < len(primary.split()):
            primary = shorter
    if not primary and not fallback:
        raise ValueError("empty initial query")
    return primary or fallback, fallback, anchor


def choices(task, ids, selected, anchor, budget):
    """Open literal variants and matching duplicates alongside model selections."""
    selected = list(dict.fromkeys(selected))
    titles = {base.clean(ids[k]["title"]).casefold() for k in selected}
    terms = set(re.findall(r"\w+", anchor.casefold()))
    literal, duplicates = [], []
    for k, card in ids.items():
        title = base.clean(card["title"]).casefold()
        if terms and terms.issubset(re.findall(r"\w+", title)):
            literal.append(k)
        elif title in titles and k not in selected:
            duplicates.append(k)
    keys = dict.fromkeys([*literal, *selected, *duplicates])
    return [k for k in keys if constraints34.compatible(task, ids[k]["title"])][:budget]


def route(gated, task, site, term, alternatives, history, cards, has_next, move, gap, log):
    gained = next(r["added"] for r in reversed(history) if r["shop"] == site)
    if gated:
        action, query, reason = gate34.explain(
            task=task,
            site=site,
            term=term,
            alternatives=alternatives,
            history=history,
            cards=cards,
            gained=gained,
            has_next=has_next,
            move=move,
            gap=gap,
        )
    else:
        # R33 retry policy, including its raw case-insensitive same-shop check.
        attempted = {r["term"].casefold() for r in history if r["shop"] == site}
        query = ""
        action = "advance"
        if move == "next_page" and has_next:
            action = "next_page"
        elif move == "retry" or not gained:
            query = next((s for s in alternatives if s and s.casefold() not in attempted), "")
            if query:
                action = "retry"
        reason = "ungated"
    log["gates"].append(dict(site=site, term=term, move=action, reason=reason, query=query))
    return action, query


def review(task, plan, offers, history, browser, ask, feedback, revisit):
    # All paths see the same public evidence and the same model review prompt.
    fields = {"mode": base.enum(*base.MODE), **{k: base.text_field(52) for k in offers}}
    instruction = base.FINAL + CHECK
    if revisit:
        fields.update(
            revisit=base.enum("finish", *base.SITES),
            query=base.text_field(),
            gap=base.text_field(90),
        )
        instruction += (
            " Revisit only for a concrete missing attribute with a new short query. "
            "Otherwise choose finish and leave query empty."
        )
    observed = {
        k: [v["store"], v["title"][:180], v["price"], v.get("description", "")[:155]]
        for k, v in offers.items()
    }
    state = dict(
        task=task,
        plan=plan,
        observed=observed,
        history=history,
        remaining_actions=p.ACTION_LIMIT - browser.used - 3,
    )
    return ask(
        base.request(instruction, state, fields),
        "review" if revisit else "answer",
        browser.used,
        feedback,
    )


def research(goal, arm, browser, ask, log):
    if arm not in p.ARMS[1:]:
        raise ValueError("unknown R34 arm")
    gated = arm != "no_gate34"
    task = research31.brief(goal)
    left = base.SITES.copy()
    schema = dict(
        first=base.enum(*left),
        query=base.text_field(),
        backup=base.text_field(),
        mode=base.enum(*base.MODE),
        criteria=base.text_field(180),
        group_by=base.text_field(),
        milestones=dict(type="array", items=base.text_field(95), minItems=1, maxItems=4),
    )
    init = ask(
        base.request(
            base.PLANNING + " " + base.FIRST + PLAN, dict(task=task, stores=left.copy()), schema
        ),
        "plan",
        0,
        "",
    )
    plan = {k: init[k] for k in ("mode", "criteria", "group_by", "milestones")}
    site = init["first"]
    primary, backup, anchor = queries(task, init)
    preferred = primary
    history: list[dict] = []
    offers: dict[str, dict] = {}
    seen = set()
    listings = {}
    log["gates"] = []
    feedback = ""
    while True:
        revisit = not left
        if not revisit:
            left.remove(site)
        code = int(site)
        term, paging = preferred, False
        reserve = 4 * len(left) + 3
        for attempt in range(2):
            cards = browser.next_page(code) if paging else browser.search(code, term)
            listings[site] = (term, cards)
            routes = left.copy() or ["finish"]
            spare = p.ACTION_LIMIT - browser.used - reserve
            ids = {str(i + 1): c for i, c in enumerate(cards) if c["url"] not in seen}
            capacity = max(0, (spare + 1) // 2)
            fields: dict = dict(next_site=base.enum(*routes))
            if ids and capacity:
                fields["open"] = dict(
                    type="array",
                    items=base.enum(*ids),
                    maxItems=min(len(ids), capacity),
                    uniqueItems=True,
                )
            adapt = not revisit and not attempt and spare >= 3
            if adapt:
                moves = ["advance", "retry"] + (["next_page"] if browser.has_next else [])
                fields.update(
                    move=base.enum(*moves), rewrite=base.text_field(), gap=base.text_field(96)
                )
            payload = dict(
                task=task,
                site=site,
                term=term,
                plan=plan,
                routes=routes,
                candidates={k: [v["title"][:185], v["price"]] for k, v in ids.items()},
                remaining_actions=spare,
                seen=history[-6:],
                collected=[s["title"][:88] for s in offers.values()][-14:],
            )
            if adapt:
                payload.update(backup=backup if term != backup else primary, feedback=feedback)
            choice = ask(
                base.request(base.PICK + (base.ADAPT if adapt else ""), payload, fields),
                "revise" if attempt or revisit else "inspect",
                browser.used,
                feedback,
            )
            keys = choices(task, ids, choice.get("open", []), anchor, capacity)
            for key in keys:
                item = browser.inspect(code, int(key) - 1)
                if item["url"] != ids[key]["url"] or item["url"] in seen:
                    raise ValueError("stale detail")
                offers[f"r{len(offers) + 1}"] = dict(item, store=site)
                seen.add(item["url"])
            history.append(dict(shop=site, term=term, cards=len(cards), added=len(keys)))
            feedback = f"Shop {site}: {len(cards)} results, {len(keys)} new details."
            if keys and not revisit:
                preferred = term
            if not adapt:
                break
            remaining = p.ACTION_LIMIT - browser.used - reserve
            action, query = route(
                gated,
                task,
                site,
                term,
                [base.clean(choice["rewrite"]), backup, primary],
                history,
                cards,
                browser.has_next,
                choice["move"],
                choice["gap"],
                log,
            )
            if action == "next_page" and remaining >= 3:
                paging = True
            elif action == "retry" and remaining >= 4:
                term = query
            else:
                break
            feedback += " " + base.clean(choice["gap"])[:96]
        if left:
            site = choice["next_site"]
            continue
        repair = not revisit and p.ACTION_LIMIT - browser.used >= 8
        result = review(task, plan, offers, history, browser, ask, feedback, repair)
        site = result.get("revisit", "finish")
        query = base.clean(result.get("query", ""))
        if site != "finish" and query:
            current, cards = listings[site]
            action, preferred = route(
                gated,
                task,
                site,
                current,
                [query],
                history,
                cards,
                False,
                "retry",
                result["gap"],
                log,
            )
            if action == "retry":
                feedback = base.clean(result["gap"])[:90]
                continue
        if arm == "no_verify34":
            urls = base.reduce_offers(offers, result)
        else:
            urls, verification = constraints34.resolve(task, offers, plan, result)
            log.update(verification)
        if len(set(urls)) != len(urls) or not set(urls) <= seen:
            raise ValueError("unverified submission")
        return browser.submit(urls)
