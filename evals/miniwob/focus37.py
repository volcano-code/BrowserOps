"""Pool visible WebMall listings across stores, rerank globally, and verify actual details."""

from __future__ import annotations

from evals.miniwob import (
    challenge36,
    focus36,
    gate34,
    native35,
    native37,
    panels36,
    planning33,
    planning35,
    rank37,
    recovery34,
    research31,
    roles35,
    routes35,
    search36,
    semantics36,
    yield37,
)

ARMS = ("hybrid37", "sparse37", "single37", "rule37")
PLAN = (
    focus36.PLAN
    + " Use a short precise 1-3 word query containing a distinctive item type, brand or model. "
    "For a vague need, infer a concrete product type likely to occur in a shop title. "
    "Use a broader single type or synonym as alternative. Do not search for an example "
    "device if the request is about a different product."
)
INSPECT = (
    "Rerank this merged shortlist by likelihood of satisfying the complete request. "
    "Return plausible listing IDs to inspect, best first, up to the supplied capacity. "
    "Keep distinct variants and vendors, including ties. Check the object being sold. "
    "Prefer lower prices for cheapest requests. Do not rule out plausible entries "
    "only because a detail is absent in the title. Reject obvious mismatches."
)


def routes(task, plan, relation, refs):
    """Preserve the proposed literal phrase alongside the attribute-free fallback."""
    short = search36.build(task, relation, refs[0] if refs else None, plan)
    exact = routes35._short(plan["query"])
    kind = routes35._kind(search36._phrase(plan["category"]))
    if relation == "direct":
        terms = [exact, kind, *short]
    else:
        # Keep the reference-aware checks in the existing constrained generator.
        terms = short
    options = routes35._unique(terms)[:6]
    if not options:
        raise ValueError("no feasible routes")
    return options


def primary(options, site, history):
    """Propagate productive routes across stores without treating clicks as relevance."""
    for term in options:
        rows = [r for r in history if gate34.normalize(r["term"]) == gate34.normalize(term)]
        if not rows or any(r["cards"] for r in rows):
            return term
    return search36.choose(options, history, site) or options[0]


def collect(arm, browser, log):
    """Reserve the remaining stores and the answer form before every extra search."""
    plan, options = log["plan"], log["routes"]
    predict = search36.forecast if arm == "rule37" else yield37.forecast
    history: list[dict] = []
    unique: dict[str, dict] = {}
    extras = 0
    sites = [plan["first"], *(s for s in planning33.SITES if s != plan["first"])]
    for i, site in enumerate(sites, 1):
        term = primary(options, site, history)
        page = False
        for listing in (1, 2):
            cards = browser.next_page(int(site)) if page else browser.search(int(site), term)
            before = len(unique)
            for pos, card in enumerate(cards):
                unique.setdefault(
                    card["url"],
                    dict(
                        title=card["title"],
                        price=card["price"],
                        url=card["url"],
                        site=site,
                        slot=native37.slot(listing, pos),
                        step=len(history),
                    ),
                )
            # No detail decisions have occurred yet. In particular, an uninspected
            # card is not a confirmed match and a click is not a training label.
            row = dict(
                shop=site,
                term=term,
                cards=len(cards),
                novel=len(unique) - before,
                opened=0,
                added=0,
            )
            history.append(row)
            event = dict(**row, keys=[], page=page, move="advance")
            log["steps"].append(event)
            if listing == 2 or extras >= 3:
                break
            remaining = panels36.ACTION_LIMIT - browser.used - 3 * (len(sites) - i) - 3
            next_page = bool(browser.has_next and cards)
            if next_page and arm == "single37":
                break
            move = "next_page" if next_page else "retry"
            probe = term if next_page else search36.choose(options, history, site)
            if not probe:
                break
            predicted = predict(history, site, probe, move, browser.has_next, remaining)
            log["forecasts"].append(
                dict(
                    site=site,
                    term=probe,
                    move=move,
                    at=browser.used,
                    requested=move,
                    executed=predicted["allow"],
                    **predicted,
                )
            )
            if not predicted["allow"]:
                break
            event.update(move=move, requested=move)
            term, page = probe, next_page
            extras += 1
    return list(unique.values())


def shortlist(task, relation, context, pool, log, browser, ask, dense):
    """Global first-stage scores, followed by a bounded model rerank on titles and prices."""
    capacity = min(20, (panels36.ACTION_LIMIT - browser.used - 3) // 2)
    log["pool"] = pool
    log["ranking"] = []
    if not pool or capacity <= 0:
        return []
    ranking = rank37.rank(task, pool, dense=dense)
    if sorted(r["index"] for r in ranking) != list(range(len(pool))):
        raise ValueError("ranker changed candidate set")
    log["ranking"] = ranking
    # Shortlist IDs refer to the ranked positions, not the original listing order.
    ids = {str(i): pool[r["index"]] for i, r in enumerate(ranking[:32], 1)}
    if len(ids) <= capacity:
        return list(ids.values())
    fields = dict(open=dict(type="array", items=planning33.enum(*ids), maxItems=capacity))
    state = dict(
        task=task,
        relation=relation,
        reference=context,
        capacity=capacity,
        offers={k: [v["title"][:154], v["price"], v["site"]] for k, v in ids.items()},
    )
    reply = ask(planning33.request(INSPECT, state, fields), "inspect", browser.used, "")
    chosen = list(dict.fromkeys(reply["open"]))
    log["shortlist"] = chosen
    # Use spare inspection capacity for exact title ties and the highest-ranked
    # candidates, even if the model has prematurely filtered on missing details.
    ties = {ids[k]["title"].casefold() for k in chosen}
    tied = [k for k, v in ids.items() if v["title"].casefold() in ties]
    order = list(dict.fromkeys(chosen + tied + list(ids)))
    return [ids[k] for k in order[:capacity]]


def verify(task, relation, context, offers, log, browser, ask):
    """Check role and factual constraints before comparing prices across sellers."""
    mode = log["plan"]["mode"]
    grouped = mode == "lowest_per_group"
    checks = log["checks"]
    keys = [k for k in offers if checks[k]["status"] != "conflict"]
    votes = dict.fromkeys(offers, "-")
    challenge = {}
    for start in range(0, len(keys), 10):
        part = keys[start : start + 10]
        details = {
            k: [
                offers[k]["title"][:180],
                offers[k]["price"],
                offers[k].get("description", "")[:220],
                checks[k]["support"][:5],
                checks[k]["missing"][:5],
            ]
            for k in part
        }
        state = dict(task=task, relation=relation, reference=context, offers=details)
        prompt = challenge36.PROMPT + (
            " Compare compatibility and alternatives with the observed reference. "
            "Do not discard an eligible item because of a cheaper offer. A separate tool "
            "will resolve all prices and ties. The last two fields are supporting evidence "
            "and possible gaps, which you must check against the text."
        )
        label = planning33.enum("eligible", "wrong_role", "spec_conflict", "unsupported")
        fields = dict.fromkeys(part, label)
        answer = ask(planning33.request(prompt, state, fields), "challenge", browser.used, "")
        challenge.update(answer)
        accepted = [k for k in part if answer[k] == "eligible"]
        if grouped and accepted:
            group = {k: planning33.text_field(40) for k in accepted}
            state["offers"] = {k: details[k] for k in accepted}
            prompt = (
                "Give the requested group value literally visible for each offer or '-' if absent."
            )
            groups = ask(planning33.request(prompt, state, group), "review", browser.used, "")
            votes.update(groups)
        else:
            votes.update(dict.fromkeys(accepted, "+"))
    urls, summary = semantics36.resolve(task, mode, offers, votes, checks)
    log.update(summary, votes=votes, challenge=challenge)
    if len(set(urls)) != len(urls) or not set(urls) <= {v["url"] for v in offers.values()}:
        raise ValueError("unobserved submission")
    return browser.submit(urls)


def research(goal, arm, browser, ask, log):
    if arm not in ARMS:
        raise ValueError("unexpected R37 policy")
    task = recovery34.isolate(research31.brief(goal))
    refs = [browser.reference(u) for u in native35.references(goal)[:2]]
    log["facts"] = [roles35.details(i) for i in refs]
    context = [
        dict(
            title=i["title"][:215],
            description=i.get("description", "")[:250],
            price=i["price"],
            attributes=planning35.fact_view(i),
        )
        for i in refs
    ]
    fields = dict(
        first=planning33.enum(*planning33.SITES),
        relation=planning33.enum(*planning35.RELATIONS),
        category=planning33.text_field(44),
        anchor=planning33.text_field(45),
        query=planning33.text_field(60),
        alternative=planning33.text_field(52),
        mode=planning33.enum(*planning33.MODE),
        group_by=planning33.text_field(36),
        criteria=planning33.text_field(155),
    )
    req = planning33.request(PLAN, dict(task=task, reference=context), fields)
    plan = ask(req, "plan", browser.used, "").copy()
    relation = planning35.relation_of(task, plan["relation"], bool(refs))
    log["suggested_mode"] = plan["mode"]
    plan["mode"] = semantics36.decide_mode(task, plan["mode"])
    log.update(
        plan=plan,
        relation=relation,
        routes=routes(task, plan, relation, refs),
        checks={},
        attributes={},
        steps=[],
        forecasts=[],
    )
    pool = collect(arm, browser, log)
    cards = shortlist(task, relation, context, pool, log, browser, ask, arm != "sparse37")
    offers = {}
    for n, card in enumerate(cards, 1):
        item = browser.inspect(int(card["site"]), card["slot"])
        if item["url"] != card["url"]:
            raise ValueError("stale detail")
        key = f"r{n}"
        offers[key] = dict(item, store=card["site"])
        check = semantics36.assess(task, relation, refs, item)
        log["checks"][key] = check
        log["attributes"][key] = roles35.details(item)
        event = log["steps"][card["step"]]
        event["keys"].append(key)
        event["opened"] += 1
        event["added"] += int(check["status"] == "supported")
    return verify(task, relation, context, offers, log, browser, ask)
