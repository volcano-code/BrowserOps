"""Evidence-guided WebMall policy. The only inputs are a user task and public browser tools."""

from __future__ import annotations

import re

from evals.miniwob import attributes35 as attrs
from evals.miniwob import constraints34, gate34, native35, recovery34, research31, routes35
from evals.miniwob import panels35 as p
from evals.miniwob import planning33 as base

RELATIONS = ("direct", "same", "compatible", "substitute")
PLAN = (
    "Plan the search. category is the item to BUY, not the reference device. "
    "same = exact item sold in another shop, compatible = works with the reference, "
    "substitute = different item meeting the reference requirements. Otherwise choose direct. "
    "Use one short 1-3 word literal query for real shop search and a distinct broader alternative. "
    "Prefer a model code for the same product. For compatible parts prefer a socket or standard. "
    "Keep exclusions, colors, vague adjectives and comparisons out of the query. "
    "Put them in criteria. For minima per capacity, variant or model choose lowest_per_group."
)
PICK = (
    "Select the IDs of plausible offers to inspect, best first. Preserve distinct offers across "
    "sellers. Prefer the target product over its accessories. Do not open an unrelated item. "
    "A missing specification may be on its detail page. For the cheapest, prioritize low prices; "
    "for a superlative, compare actual specifications. Return an empty list if none apply. "
    "Choose which remaining store to visit next."
)
REVISE = (
    "Replan from evidence. Pick a short different query to find a missing variant or relax an "
    "over-specific search, turn a page if more relevant results are likely, or leave the store. "
    "Do not retry without a concrete gap. Keep the target category, avoid excluded terms. "
    "Use the observed routes when possible. The same query can be useful in another store."
)
FINAL = (
    "Review every visited offer against the user task and observed facts. Mark eligible offers "
    "with + and rejected offers with -. For lowest_per_group use a real attribute value as the "
    "group instead of +. A price tool will compare all eligible prices and preserve all ties. "
    "Do not prune eligible items for price. Reject accessories unless requested. "
    "Check that a substitute is distinct and meets each minimum. Compatibility requires actual "
    "evidence. The same SKU at another seller is not an alternative unless requested. "
    "Do not treat absent attributes as established facts."
)


def relation_of(task: str, kind: str, has_link: bool):
    """Only override unambiguous wording. Never infer a relation from a task ID."""
    text = task.casefold()
    if not has_link:
        return "direct"
    if re.search(r"\b(alternative|substitute|replacement)s?\b", text):
        return "substitute"
    if re.search(r"\b(compatible|compatibility|works? with|fit|matching)\b", text):
        return "compatible"
    if re.search(r"\b(this specific|this exact|same product|same item|identical)\b", text):
        return "same"
    return kind


def fact_view(item):
    return {k: v for k, v in attrs.extract(item).items() if k != "source"}


def assess(task, relation, refs, item):
    """Merge per-device evidence without dropping a conflicting or absent property."""
    records = [attrs.compare(task, relation, ref, item) for ref in (refs or [None])]
    combined = {
        k: list(dict.fromkeys(note for record in records for note in record[k]))
        for k in ("support", "conflicts", "missing")
    }
    if any(r["status"] == "conflict" for r in records):
        status = "conflict"
    elif all(r["status"] == "supported" for r in records):
        status = "supported"
    else:
        status = "unknown"
    return dict(status=status, **combined)


def shortlist(
    cards,
    seen,
    task,
    relation,
    refs,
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
):
    ids = {str(i): c for i, c in enumerate(cards, 1) if c["url"] not in seen}
    # Leave a fair share of the remaining pairs of detail/back actions to later stores.
    capacity = min(7, max(0, (spare + 1) // 2))
    if not ids or not capacity:
        return [], left[0] if left else "finish"
    choices = list(left) or ["finish"]
    fields = {
        "open": dict(type="array", items=base.enum(*ids), maxItems=min(capacity, len(ids))),
        "next_site": base.enum(*choices),
    }
    state = dict(
        task=task,
        relation=relation,
        reference=refs,
        plan=plan,
        site=site,
        term=term,
        routes=routes,
        remaining=choices,
        history=history[-5:],
        already_open=[x["title"][:65] for x in list(offers.values())[-8:]],
        offers={k: [v["title"][:162], v["price"]] for k, v in ids.items()},
    )
    reply = ask(base.request(PICK, state, fields), "inspect", browser.used, "")
    selected = list(dict.fromkeys(reply["open"]))
    # Keep tied listings and literal part numbers even when the model selected a subset.
    titles = {ids[k]["title"].casefold() for k in selected}
    anchors = {
        word
        for word in re.findall(r"[a-z0-9]+", term.casefold())
        if len(word) >= 4 and any(c.isdigit() for c in word)
    }
    extras = []
    for k, card in ids.items():
        title = card["title"].casefold()
        if title in titles or (anchors and anchors.issubset(re.findall(r"[a-z0-9]+", title))):
            extras.append(k)
    return list(dict.fromkeys(selected + extras))[:capacity], reply["next_site"]


def conclude(task, plan, offers, log, refs, ask, browser):
    mode = plan["mode"]
    relation = log["relation"]
    checks = log["checks"]
    observed = {}
    for key, item in offers.items():
        observed[key] = [
            item["title"][:171],
            item["price"],
            item.get("description", "")[:145],
            checks[key]["status"],
            checks[key]["support"],
            checks[key]["missing"],
        ]
    if not observed:
        log["selected"] = []
        return browser.submit([])
    label = base.text_field(36) if mode == "lowest_per_group" else base.enum("+", "-")
    fields = {k: label for k in observed}
    state = dict(task=task, reference=refs, plan=plan, relation=relation, observed=observed)
    verdict = ask(base.request(FINAL, state, fields), "review", browser.used, "")
    decision = dict(verdict, mode=mode)
    permitted = {}
    rejected = {}
    for key, item in offers.items():
        evidence = checks[key]
        if evidence["status"] == "conflict":
            rejected[key] = "conflicting attributes"
        elif (
            relation in ("compatible", "substitute")
            and refs
            and not evidence["support"]
            and evidence["missing"]
        ):
            rejected[key] = "unconfirmed relation"
        else:
            permitted[key] = item
    if relation == "direct" and mode == "lowest_per_group":
        urls, summary = constraints34.resolve(task, permitted, plan, decision)
        rejected.update(summary["rejected"])
        log["groups"] = summary["groups"]
    else:
        urls = base.reduce_offers(permitted, decision)
    log["selected"] = [k for k, v in offers.items() if v["url"] in urls]
    log["rejected"] = {
        k: rejected.get(k, "review or price") for k in offers if k not in log["selected"]
    }
    if len(set(urls)) != len(urls) or not set(urls) <= {v["url"] for v in offers.values()}:
        raise ValueError("unobserved submission")
    return browser.submit(urls)


def research(goal, arm, browser, ask, log):
    if arm not in p.ARMS[1:]:
        raise ValueError("unknown retrieval policy")
    raw = research31.brief(goal)
    task = recovery34.isolate(raw)
    links = native35.references(goal)
    references = [] if arm == "no_ref35" else [browser.reference(url) for url in links[:2]]
    log["facts"] = [attrs.extract(item) for item in references]
    context = [
        dict(
            title=item["title"][:215],
            price=item["price"],
            description=item.get("description", "")[:250],
            attributes=fact_view(item),
        )
        for item in references
    ]
    fields = dict(
        first=base.enum(*base.SITES),
        relation=base.enum(*RELATIONS),
        category=base.text_field(45),
        anchor=base.text_field(48),
        query=base.text_field(64),
        alternative=base.text_field(64),
        mode=base.enum(*base.MODE),
        group_by=base.text_field(42),
        criteria=base.text_field(175),
    )
    plan = ask(
        base.request(PLAN, dict(task=raw, reference=context), fields), "plan", browser.used, ""
    )
    relation = relation_of(task, plan["relation"], bool(links))
    routes = routes35.build(task, relation, references[0] if references else None, plan)
    if not routes:
        raise ValueError("no feasible routes")
    log.update(plan=plan, relation=relation, routes=routes, checks={}, steps=[], attributes={})
    adaptive = arm != "no_replan35"
    checks = log["checks"]
    site = plan["first"]
    history: list[dict] = []
    left = base.SITES.copy()
    seen = set()
    offers: dict[str, dict] = {}
    corrections = 0
    while left:
        left.remove(site)
        code = int(site)
        term = routes35.choose(routes, history, site) if adaptive else routes[0]
        if not term:
            term = routes[0]
        reserve = 4 * len(left) + 3
        page = False
        for attempt in range(2):
            cards = browser.next_page(code) if page else browser.search(code, term)
            spare = p.ACTION_LIMIT - browser.used - reserve
            keys, next_site = shortlist(
                cards,
                seen,
                raw,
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
            details = []
            for key in keys:
                card = cards[int(key) - 1]
                if card["url"] in seen:
                    continue
                item = browser.inspect(code, int(key) - 1)
                if item["url"] != card["url"]:
                    raise ValueError("stale detail")
                seen.add(item["url"])
                ref = f"r{len(offers) + 1}"
                offers[ref] = dict(item, store=site)
                checks[ref] = assess(task, relation, references, item)
                log["attributes"][ref] = attrs.extract(item)
                details.append(ref)
            viable = [k for k in details if checks[k]["status"] != "conflict"]
            supported = [k for k in viable if checks[k]["status"] == "supported"]
            # Evidence, not just clicks, determines which route is propagated.
            gain = len(supported if references and relation != "direct" else viable)
            row = dict(shop=site, term=term, cards=len(cards), added=gain)
            history.append(row)
            event = dict(**row, opened=details, move="advance", page=page)
            log["steps"].append(event)
            if (
                not adaptive
                or attempt
                or corrections >= 3
                or p.ACTION_LIMIT - browser.used - reserve < 5
                or gain
                and not (browser.has_next and plan["mode"] == "all" and len(viable) >= 3)
            ):
                break
            alt = routes35.choose(routes, history, site)
            if not alt and not browser.has_next:
                break
            options = (
                ["advance"]
                + (["retry"] if alt else [])
                + (["next_page"] if browser.has_next else [])
            )
            state = dict(
                task=task,
                reference=context,
                plan=plan,
                observations=history,
                details={k: [offers[k]["title"][:120], checks[k]] for k in details},
                alternate=alt,
                options=routes,
                remaining=left,
                budget=p.ACTION_LIMIT - browser.used,
            )
            schema = dict(
                move=base.enum(*options), gap=base.text_field(75), query=base.text_field(65)
            )
            choice = ask(
                base.request(REVISE, state, schema),
                "replan",
                browser.used,
                f"Store {site}: {gain} viable details.",
            )
            event.update(gap=choice["gap"], requested=choice["move"])
            if choice["move"] == "next_page":
                page = True
                event["move"] = "next_page"
            elif choice["move"] == "retry" or (not cards and alt and corrections < 2):
                proposed = routes35.choose(routes, history, site, choice["query"], choice["gap"])
                if not proposed or gate34.normalize(proposed) == gate34.normalize(term):
                    break
                event.update(move="retry", query=proposed)
                term = proposed
            else:
                break
            corrections += 1
        site = next_site
    return conclude(task, plan, offers, log, context, ask, browser)
