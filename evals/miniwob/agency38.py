"""Observation-driven searches and evidence-dependent decisions for four local storefronts."""

from __future__ import annotations

import re

from evals.miniwob import (
    evidence38,
    focus37,
    gate34,
    native35,
    native37,
    planning35,
    rank37,
    recovery34,
    relations38,
    research31,
    roles35,
    routes35,
    search36,
    semantics36,
    value38,
)
from evals.miniwob import panels38 as p
from evals.miniwob import (
    planning33 as schema,
)

PLAN = (
    "You control a four-store browser. Identify the thing being bought. Return very short "
    "fields. 'same' means identical to a linked product, 'substitute' means a different "
    "product, 'compatible' means a related part, 'direct' otherwise. category is a singular "
    "product noun, anchor is a distinctive brand/model/series or interface for the target. "
    "query is the most selective 1-2 literal words likely in every relevant title. Prefer "
    "a distinctive model code if specified. Preserve hyphens in codes. Do not put value "
    "ranges, generic adjectives, prices, colors or a reference device in the search. "
    "alternative is a different, broader single word. criteria is a terse checklist. "
    "Use all for every matching offer, lowest for global minimum, lowest_per_group only "
    "for separately requested groups."
)
REVISE = (
    "Diagnose this search from visible results. Empty stores are normal. For irrelevant, "
    "very broad or zero results, suggest a different literal 1-2 word shop search. "
    "Prefer a product line or model found in evidence. Avoid repeating failed words. "
    "Choose retry only for a specific missing variant or a poor search. Use next_page "
    "if the same term is productive and the results are truncated, otherwise leave. "
    "For the other stores choose keep to preserve a good query, or switch to the rewrite. "
    "Do not change the purchase or remove user constraints."
)
PICK = (
    "Select listing IDs to visit. Include all plausible variants and sellers that could "
    "satisfy the user. Prefer exact model codes, mandatory features and the correct object "
    "being sold. A missing detail is not a conflict. For cheapest choices compare the "
    "cheapest plausible variants first. Include all requested groups. Do not fill spare "
    "capacity with irrelevant items. Return each ID only once."
)


def terms(task, plan, relation, refs):
    """Prefer short, grounded product identifiers over long descriptions."""
    base = search36.build(task, relation, refs[0] if refs else None, plan)
    query = routes35._short(plan["query"])
    kind = routes35._kind(search36._phrase(plan["category"]))
    source = (
        task if relation == "direct" else refs[0]["title"] if relation == "same" and refs else ""
    )
    words = routes35._tokens(source)
    codes = [
        w
        for w in words
        if routes35._code([w]) and len(w) >= 4 and not re.fullmatch(r"\d+[xX]\d+", w)
    ]
    anchor = routes35._short(plan["anchor"])
    exact = next((w for w in codes if w.casefold() in (query + " " + anchor).casefold()), "")
    if relation == "direct":
        exact = evidence38.required_code(task) or exact
    tight = search36._phrase(query)
    if len(tight.split()) > 2:
        tight = " ".join(tight.split()[:2])
    if relation in ("compatible", "substitute"):
        options = base
    else:
        options = routes35._unique([exact, tight, query, anchor, *base, kind])
    if not options:
        raise ValueError("no search terms")
    return options[:7]


def observe(browser, site, query, page, log, history, cards):
    found = browser.next_page(int(site)) if page else browser.search(int(site), query)
    listing = 1 + sum(1 for row in history if row["shop"] == site)
    before = len(cards)
    for pos, item in enumerate(found):
        cards.setdefault(
            item["url"], dict(item, site=site, slot=native37.slot(listing, pos), step=len(history))
        )
    row = dict(
        shop=site, term=query, cards=len(found), novel=len(cards) - before, opened=0, added=0
    )
    history.append(row)
    event = dict(**row, keys=[], page=page, move="advance")
    log["steps"].append(event)
    return found, event


def replan(task, context, log, ask, browser, history, found):
    fields = dict(
        gap=schema.enum("empty", "wrong_product", "missing_variant", "truncated", "covered"),
        move=schema.enum("advance", "retry", *(["next_page"] if browser.has_next else [])),
        rewrite=schema.text_field(40),
        future=schema.enum("keep", "switch"),
    )
    state = dict(
        task=task,
        reference=context,
        plan=log["plan"],
        routes=log["routes"],
        attempts=[[h["shop"], h["term"], h["cards"]] for h in history],
        has_next=browser.has_next,
        examples=[i["title"][:110] for i in found[:7]],
    )
    choice = ask(schema.request(REVISE, state, fields), "revise", browser.used, "")
    log["revision"] = choice
    return choice


def collect(task, context, arm, browser, ask, log):
    plan = log["plan"]
    routes = list(log["routes"])
    sites = [plan["first"], *(s for s in schema.SITES if s != plan["first"])]
    dynamic = arm != p.STATIC
    code = evidence38.required_code(task) if log.get("relation") == "direct" else ""
    queries = []
    history = []
    cards = {}
    extras = 0
    # A mid-course model decision can affect both the current store and future ones.
    for i, site in enumerate(sites):
        query = routes[0]
        found, event = observe(browser, site, query, False, log, history, cards)
        queries.append(query)
        if extras >= 3:
            continue
        rewrite = ""
        move = "next_page" if browser.has_next else "retry"
        if (
            dynamic
            and "revision" not in log
            and (i > 0 or not found or browser.has_next or len(found) > 5)
        ):
            choice = replan(task, context, log, ask, browser, history, found)
            move = choice["move"]
            rewrite = routes35._short(choice["rewrite"])
            if rewrite and choice["future"] == "switch" and choice["gap"] != "covered":
                routes = routes35._unique([rewrite, *routes])
        elif found and not browser.has_next:
            # Only retry a nonempty terminal page if the earlier diagnostic indicated a gap.
            move = "advance"
        if dynamic and code and any(evidence38.mentions(c["title"], code) for c in found):
            routes = routes35._unique([query, *routes])
            if not browser.has_next:
                move = "advance"
        if move == "advance":
            continue
        page = move == "next_page"
        alternatives = routes35._unique([rewrite, *routes[1:], plan["alternative"], *routes])
        tried_empty = {
            gate34.normalize(r["term"])
            for r in history
            if r["cards"] == 0
            and sum(h["cards"] == 0 and h["term"] == r["term"] for h in history) >= 2
        }
        probe = (
            query
            if page
            else next(
                (
                    w
                    for w in alternatives
                    if gate34.normalize(w) != gate34.normalize(query)
                    and gate34.normalize(w) not in tried_empty
                ),
                "",
            )
        )
        if not probe:
            continue
        remaining = p.ACTIONS - browser.used - 3 * (len(sites) - i - 1) - 3
        pred = value38.forecast(history, site, probe, move, browser.has_next, remaining)
        execute = pred["allow"] or (arm == p.FREE and pred["admissible"])
        log["forecasts"].append(
            dict(site=site, term=probe, move=move, at=browser.used, executed=execute, **pred)
        )
        if execute:
            event.update(move=move)
            more, _ = observe(browser, site, probe, page, log, history, cards)
            extras += 1
            if dynamic and not found and more and not page:
                routes = routes35._unique([probe, *routes])
        if dynamic and not found and query == routes[0] and gate34.normalize(query) in tried_empty:
            productive = next((r["term"] for r in reversed(history) if r["cards"]), None)
            fallback = productive or probe
            routes = routes35._unique([fallback, *routes])
    log["primary"] = queries
    return list(cards.values())


def shortlist(task, context, pool, log, browser, ask):
    budget = min(16, (p.ACTIONS - browser.used - 3) // 2)
    log.update(pool=pool, ranking=[], shortlist=[])
    if not pool or budget <= 0:
        return []
    plan = log["plan"]
    target = " ".join(
        [
            plan["category"],
            plan["anchor"],
            task,
            *[x["title"] for x in context if log["relation"] == "same"],
        ]
    )
    ranked = rank37.rank(target, pool)
    log["ranking"] = ranked
    # Group equivalent titles for inspection only. Retain every seller, price and URL.
    groups = {}
    for row in ranked:
        card = pool[row["index"]]
        key = " ".join(card["title"].casefold().split())
        groups.setdefault(key, []).append(card)
    ids = {str(i): v for i, v in enumerate(list(groups.values())[:32], 1)}
    state = dict(
        task=task,
        reference=context,
        plan=plan,
        capacity=budget,
        items={k: [g[0]["title"][:145], [x["price"] for x in g[:4]]] for k, g in ids.items()},
    )
    fields = dict(open=dict(type="array", items=schema.enum(*ids), maxItems=min(budget, len(ids))))
    reply = ask(schema.request(PICK, state, fields), "inspect", browser.used, "")
    picked = list(dict.fromkeys(reply["open"]))
    log["shortlist"] = picked
    # A small, fixed exploration allowance checks plausible omissions on the actual detail page.
    order = picked + [k for k in ids if k not in picked][:2]
    return [card for k in order for card in ids[k]][:budget]


def research(goal, arm, browser, ask, log):
    if re.search(
        r"\b(?:only|solely) (?:the )?product titles? and (?:listed )?prices?\b", goal, re.I
    ):
        browser = evidence38.TitleView(browser)
    if arm == p.OLD:
        return focus37.research(goal, arm, browser, ask, log)
    if arm not in p.ARMS:
        raise ValueError("unknown treatment")
    task = recovery34.isolate(research31.brief(goal))
    refs = [browser.reference(u) for u in native35.references(goal)[:2]]
    context = [
        dict(
            title=r["title"][:215],
            description=r.get("description", "")[:250],
            price=r["price"],
            attributes=planning35.fact_view(r),
        )
        for r in refs
    ]
    fields = dict(
        first=schema.enum(*schema.SITES),
        relation=schema.enum(*planning35.RELATIONS),
        category=schema.text_field(38),
        anchor=schema.text_field(35),
        query=schema.text_field(44),
        alternative=schema.text_field(32),
        mode=schema.enum(*schema.MODE),
        criteria=schema.text_field(110),
    )
    plan = ask(
        schema.request(PLAN, dict(task=task, reference=context), fields), "plan", browser.used, ""
    ).copy()
    relation = planning35.relation_of(task, plan["relation"], bool(refs))
    log["suggested_mode"] = plan["mode"]
    plan["mode"] = semantics36.decide_mode(task, plan["mode"])
    log.update(
        plan=plan,
        relation=relation,
        routes=terms(task, plan, relation, refs),
        checks={},
        attributes={},
        steps=[],
        forecasts=[],
        facts=[roles35.details(r) for r in refs],
    )
    pool = collect(task, context, arm, browser, ask, log)
    selected = shortlist(task, context, pool, log, browser, ask)
    offers = {}
    check = semantics36.assess if arm == p.SIMPLE else relations38.assess
    for i, card in enumerate(selected, 1):
        item = browser.inspect(int(card["site"]), card["slot"])
        if item["url"] != card["url"]:
            raise ValueError("wrong product on detail page")
        key = f"r{i}"
        offers[key] = dict(item, store=card["site"])
        result = check(task, relation, refs, item)
        if arm != p.SIMPLE:
            result = evidence38.bind(task, relation, item, result)
        log["checks"][key] = result
        log["attributes"][key] = roles35.details(item)
        event = log["steps"][card["step"]]
        event["keys"].append(key)
        event["opened"] += 1
        event["added"] += int(result["status"] == "supported")
    decide = focus37.verify if arm == p.SIMPLE else relations38.verify
    return decide(task, relation, context, offers, log, browser, ask)
