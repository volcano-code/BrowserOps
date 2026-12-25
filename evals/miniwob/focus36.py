"""Policy over the user request and observed offers only. No grader or task registry access."""

from __future__ import annotations

from evals.miniwob import (
    gate34,
    native35,
    recovery34,
    research31,
    roles35,
    routes35,
    search36,
    semantics36,
)
from evals.miniwob import panels36 as p
from evals.miniwob import planning33 as base
from evals.miniwob import planning35 as prior

PLAN = (
    "Plan a four-store search. Identify what the user wants to purchase. "
    "The reference is context: same = identical item from any seller; compatible = a part, "
    "device or accessory for the reference; substitute = a different product meeting minimum "
    "requirements. Otherwise choose direct. Propose a precise query, category, distinguishing "
    "anchor (if any) and a shorter alternative. Put mandatory constraints in criteria, state "
    "per-unit versus total. Use all unless cheapest is requested; lowest_per_group requires "
    "specific groups in the request. Name the requested grouping, or leave blank."
)
REVIEW = (
    "The listed items were inspected. Return your decision for each. The products must satisfy "
    "the complete request. Match the object for sale, not incidental mentions of parts or ports. "
    "Check per-unit and total sizes, port direction, model, exclusions, price and compatibility. "
    "A reference device is not itself a component for it. A substitute must be distinct. "
    "Do not invent missing facts. If a condition is essential and unsupported reject. Do not "
    "discard eligible items for being more expensive; prices and ties are resolved separately. "
    "Use booleans for eligibility, or a literal group value from the title for grouped minima "
    "('-' if ineligible)."
)


def decide(task, plan, relation, context, offers, log, ask, browser):
    if not offers:
        log.update(selected=[], rejected={})
        return browser.submit([])
    mode = plan["mode"]
    checks = log["checks"]
    approved = {k: v for k, v in offers.items() if checks[k]["status"] != "conflict"}
    votes = dict.fromkeys(offers, "-")
    grouped = mode == "lowest_per_group"
    # Reserve context for the reference and task even on long pages.
    keys = list(approved)
    for start in range(0, len(keys), 12):
        part = keys[start : start + 12]
        details = {
            k: [
                approved[k]["title"][:198],
                approved[k]["price"],
                approved[k].get("description", "")[:155],
                checks[k]["support"][:5],
                checks[k]["missing"][:5],
            ]
            for k in part
        }
        fields = {k: base.text_field(40) if grouped else dict(type="boolean") for k in part}
        state = dict(
            task=task,
            relation=relation,
            reference=context,
            mode=mode,
            criteria=plan["criteria"],
            offers=details,
        )
        reply = ask(base.request(REVIEW, state, fields), "review", browser.used, "")
        votes.update({k: v if grouped else "+" if v else "-" for k, v in reply.items()})
    urls, summary = semantics36.resolve(task, mode, offers, votes, checks)
    log.update(summary)
    log["votes"] = votes
    if len(set(urls)) != len(urls) or not set(urls) <= {i["url"] for i in offers.values()}:
        raise ValueError("unobserved submission")
    return browser.submit(urls)


def recommend(
    history, routes, chooser, site, has_next, remaining, plan, details, task, refs, ask, browser
):
    row = history[-1]
    term = row["term"]
    alt = chooser(routes, history, site)
    options = ["advance"] + (["retry"] if alt else []) + (["next_page"] if has_next else [])
    if len(options) == 1:
        return None
    state = dict(
        task=task,
        reference=refs,
        plan=plan,
        history=history[-5:],
        just_opened=details,
        alternate=alt,
        routes=routes,
        spare_actions=remaining,
    )
    fields = dict(move=base.enum(*options), query=base.text_field(54), gap=base.text_field(74))
    reply = ask(base.request(prior.REVISE, state, fields), "replan", browser.used, "")
    move = reply["move"]
    # A completely empty page with a different available route is a fallback
    # proposal. It is scored just like a model proposal, never a free action.
    if move == "advance" and not row["cards"] and alt:
        move = "retry"
    if move == "advance":
        return None
    if move == "retry":
        query = chooser(routes, history, site, reply["query"], reply["gap"]) or alt
        if not query or gate34.normalize(query) == gate34.normalize(term):
            return None
    else:
        query = term
    predicted = search36.forecast(history, site, query, move, has_next, remaining)
    return dict(
        site=site,
        term=query,
        move=move,
        requested=reply["move"],
        gap=reply["gap"],
        at=browser.used,
        **predicted,
    )


def research(goal, arm, browser, ask, log):
    if arm not in p.ARMS[1:]:
        raise ValueError("unexpected R36 policy")
    split = arm != "coupled36"
    semantics = arm != "simple36"
    gate = arm != "no_gate36"
    raw = research31.brief(goal)
    task = recovery34.isolate(raw)
    refs = [browser.reference(url) for url in native35.references(goal)[:2]]
    log["facts"] = [roles35.details(i) for i in refs]
    context = [
        dict(
            title=i["title"][:215],
            description=i.get("description", "")[:250],
            price=i["price"],
            attributes=prior.fact_view(i),
        )
        for i in refs
    ]
    fields = dict(
        first=base.enum(*base.SITES),
        relation=base.enum(*prior.RELATIONS),
        category=base.text_field(44),
        anchor=base.text_field(45),
        query=base.text_field(60),
        alternative=base.text_field(52),
        mode=base.enum(*base.MODE),
        group_by=base.text_field(36),
        criteria=base.text_field(155),
    )
    plan = ask(
        base.request(PLAN, dict(task=task, reference=context), fields), "plan", browser.used, ""
    ).copy()
    log["suggested_mode"] = plan["mode"]
    if semantics:
        plan["mode"] = semantics36.decide_mode(task, plan["mode"])
    relation = prior.relation_of(task, plan["relation"], bool(refs))
    search = search36 if split else routes35
    routes = search.build(task, relation, refs[0] if refs else None, plan)
    if not routes:
        raise ValueError("no feasible routes")
    assess = semantics36.assess if semantics else prior.assess
    log.update(
        plan=plan,
        relation=relation,
        routes=routes,
        checks={},
        attributes={},
        steps=[],
        forecasts=[],
    )
    checks = log["checks"]
    left = base.SITES.copy()
    site = plan["first"]
    seen = set()
    listed = set()
    history: list[dict] = []
    offers: dict[str, dict] = {}
    extras = 0
    while left:
        left.remove(site)
        code = int(site)
        term = search.choose(routes, history, site) or routes[0]
        reserve = 4 * len(left) + 3
        page = False
        for attempt in range(2):
            cards = browser.next_page(code) if page else browser.search(code, term)
            candidates = {c["url"] for c in cards}
            novel = len(candidates - listed)
            listed.update(candidates)
            spare = p.ACTION_LIMIT - browser.used - reserve
            keys, next_site = prior.shortlist(
                cards,
                seen,
                task,
                relation,
                context,
                plan,
                routes,
                site,
                term,
                left,
                history,
                offers,
                spare,
                ask,
                browser,
            )
            opened = []
            for index in keys:
                card = cards[int(index) - 1]
                if card["url"] in seen:
                    continue
                item = browser.inspect(code, int(index) - 1)
                if item["url"] != card["url"]:
                    raise ValueError("stale detail")
                seen.add(item["url"])
                key = f"r{len(offers) + 1}"
                offers[key] = dict(item, store=site)
                checks[key] = assess(task, relation, refs, item)
                log["attributes"][key] = roles35.details(item)
                opened.append(key)
            gain = sum(
                checks[k]["status"] == "supported"
                or (not refs and checks[k]["status"] == "unknown")
                for k in opened
            )
            record = dict(
                shop=site, term=term, cards=len(cards), novel=novel, opened=len(opened), added=gain
            )
            history.append(record)
            event = dict(**record, keys=opened, page=page, move="advance")
            log["steps"].append(event)
            spare = p.ACTION_LIMIT - browser.used - reserve
            if (
                attempt
                or extras >= 3
                or spare < 5
                or (gain and not (browser.has_next and plan["mode"] == "all"))
            ):
                break
            details = {k: [offers[k]["title"][:100], checks[k]] for k in opened}
            proposed = recommend(
                history,
                routes,
                search.choose,
                site,
                browser.has_next,
                spare,
                plan,
                details,
                task,
                context,
                ask,
                browser,
            )
            if not proposed:
                break
            proposed["executed"] = proposed["allow"] or not gate
            log["forecasts"].append(proposed)
            if not proposed["executed"]:
                break
            event.update(move=proposed["move"], requested=proposed["requested"])
            page = proposed["move"] == "next_page"
            term = proposed["term"]
            extras += 1
        site = next_site
    if semantics:
        return decide(task, plan, relation, context, offers, log, ask, browser)
    return prior.conclude(task, plan, offers, log, context, ask, browser)
