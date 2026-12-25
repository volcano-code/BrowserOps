"""Evidence-constrained multi-route controller. Inputs are request and browser observations only."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from browserops_agent import product_evidence as evidence
from evals.miniwob import (
    agency38,
    evidence38,
    focus37,
    gate34,
    native35,
    planning35,
    recovery34,
    relations38,
    research31,
    roles35,
    routes35,
    semantics36,
    value39,
)
from evals.miniwob import panels38 as p
from evals.miniwob import planning33 as schema

NEW = "evidence39"
FREE = "ungated39"
ARMS = (NEW, FREE)


def plan_purchase(task, context, browser, ask):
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
    return ask(
        schema.request(agency38.PLAN, dict(task=task, reference=context), fields),
        "plan",
        browser.used,
        "",
    ).copy()


def routes(task, spec, refs, plan):
    base = agency38.terms(task, plan, spec.relation, refs)
    targets = spec.routes()
    if spec.codes and spec.role == "processor":
        # A compact suffix is often more selective than a CPU-family phrase.
        suffix = re.split("[ -]", spec.codes[0])[-1]
        targets = [suffix, *targets, "CPU " + suffix]
    if spec.relation == "same" and refs:
        terms = sorted(evidence.identifiers(refs[0]["title"]), key=lambda w: (-len(w), w))
        # Try a grounded model identifier before broad seller-specific prose.
        if terms and len(terms[0]) >= 5:
            targets.append(terms[0])
    if spec.relation == "compatible" and not targets and spec.role:
        # Keep one discriminator when backing off from a long accessory request.
        words = routes35._tokens(
            re.split(r"\b(?:compatible|for my|for this)\b", task, maxsplit=1, flags=re.I)[0]
        )
        if words and len(words) > 2:
            targets = [
                f"{word} {spec.role}"
                for word in words
                if word[:1].isupper() and word.isalpha() and len(word) > 2
            ][:2]
    result = routes35._unique([routes35._short(x) for x in [*targets, *base]])[:10]
    if not result:
        raise ValueError("no grounded routes")
    return result


def check_card(spec, refs, card):
    check = evidence.inspect_title(spec, card["title"], refs[0]["title"] if refs else "")
    for ref in refs:
        if card["url"] == ref["url"] and spec.relation in ("compatible", "substitute"):
            check["conflicts"].append("reference itself")
        if spec.other_store and urlsplit(card["url"]).netloc == urlsplit(ref["url"]).netloc:
            check["conflicts"].append("reference store")
    check["admissible"] = not (check["conflicts"] or check["missing"])
    return check


def pick_probe(task, spec, log, history, choice, site, has_next, remaining, covered):
    current = history[-1]["term"]
    phrase = routes35._short(choice.get("rewrite", ""))
    terms = routes35._unique([phrase, *log["routes"]])
    candidates = []
    anchors = set()
    for term in spec.routes():
        anchors.update(evidence.tokens(term))
    if not anchors and spec.relation == "same":
        anchors.update(evidence.tokens(log["plan"]["anchor"]))
    if spec.role == "processor" and spec.codes:
        anchors = {re.split("[ -]", spec.codes[0])[-1]}
    # Consider one page and all distinct alternate searches before spending a step.
    moves = ([("next_page", current)] if has_next else []) + [("retry", s) for s in terms]
    for move, term in moves:
        matched = bool(evidence.tokens(term) & anchors) if anchors else len(term.split()) > 1
        pred = value39.forecast(
            history,
            site,
            term,
            move,
            has_next,
            remaining,
            covered=covered,
            precise=bool(spec.codes or spec.capacity_gb),
            anchored=matched,
        )
        if not pred["admissible"]:
            continue
        empty = sum(
            h["cards"] == 0 and gate34.normalize(h["term"]) == gate34.normalize(term)
            for h in history
        )
        if move == "retry" and empty >= 2:
            continue
        score = pred["value"] - pred["cost"]
        # Small tie-breaking preferences. They do not change predicted probabilities.
        score += 0.006 * matched + 0.003 * (move == choice.get("move")) + 0.002 * (term == phrase)
        candidates.append(dict(site=site, term=term, move=move, priority=round(score, 8), **pred))
    return sorted(candidates, key=lambda x: -x["priority"])


def collect(task, spec, context, refs, arm, browser, ask, log):
    sites = [log["plan"]["first"]] + [s for s in schema.SITES if s != log["plan"]["first"]]
    history = []
    cards = {}
    primary = log["routes"][0]
    extra = 0
    for i, site in enumerate(sites):
        log["primary"].append(primary)
        found, event = agency38.observe(browser, site, primary, False, log, history, cards)
        covered = any(check_card(spec, refs, x)["admissible"] for x in found)
        if len(spec.codes) > 1:
            missing = [
                k for k in spec.codes if not any(evidence.literal(c["title"], k) for c in found)
            ]
            covered = not missing
        if extra >= 3 or (covered and not browser.has_next and (spec.codes or spec.capacity_gb)):
            continue
        choice = {}
        if "revision" not in log and (not covered or browser.has_next or i == 1):
            choice = agency38.replan(task, context, log, ask, browser, history, found)
        if covered and not browser.has_next and choice.get("move", "advance") == "advance":
            continue
        remaining = p.ACTIONS - browser.used - 3 * (len(sites) - i - 1) - 3
        options = pick_probe(
            task, spec, log, history, choice, site, browser.has_next, remaining, covered
        )
        log["alternatives"].append(options)
        best = next((q for q in options if q["allow"] or arm == FREE), None)
        if not options:
            continue
        log["forecasts"].append(
            dict(best or options[0], at=browser.used, executed=best is not None)
        )
        if not best:
            continue
        page = best["move"] == "next_page"
        event["move"] = best["move"]
        more, _ = agency38.observe(browser, site, best["term"], page, log, history, cards)
        extra += 1
        # Only propagate a rewrite after observing evidence for it.
        if (
            not page
            and (not covered or choice.get("future") == "switch")
            and any(check_card(spec, refs, c)["admissible"] for c in more)
        ):
            primary = best["term"]
    return list(cards.values())


def assess(task, spec, refs, item):
    facts = check_card(spec, refs, item)
    base = relations38.assess(task, spec.relation, refs, item)
    failures = base["conflicts"].copy()
    if spec.capacity_gb is not None:
        # Older equality logic conflicts with an explicit ratio. Replace that check alone.
        failures = [s for s in failures if not s.startswith("capacity_gb ")]
    if (
        spec.role == "processor"
        and spec.codes
        and facts["admissible"]
        and re.search(r"\b(?:processor|cpu)\s+(?:with|w/)\s+.*cooler", item["title"], re.I)
    ):
        failures = [s for s in failures if s != "requested cpu, observed cooler"]
    failures.extend(facts["conflicts"])
    missing = list(dict.fromkeys(base["missing"] + facts["missing"]))
    support = list(dict.fromkeys(base["support"] + facts["support"]))
    return dict(
        status="conflict" if failures else "unknown" if missing else "supported",
        support=support,
        conflicts=failures,
        missing=missing,
        required_missing=facts["missing"],
        overlap=facts["overlap"],
    )


def review(task, spec, context, offers, log, browser, ask):
    checks = log["checks"]
    eligible = {
        k: item
        for k, item in offers.items()
        if not checks[k]["required_missing"] and not checks[k]["conflicts"]
    }
    # Keep the R37 eligibility prompt and tie resolver. A second, shorter LLM summary
    # cannot reverse an earlier decision. Only inspected, eligible items can reach submit.
    excluded = {
        k: checks[k]["conflicts"] + checks[k]["required_missing"]
        for k in offers
        if k not in eligible
    }
    log["excluded"] = excluded
    return focus37.verify(task, spec.relation, context, eligible, log, browser, ask)


def research(goal, arm, browser, ask, log):
    if arm not in ARMS:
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
    plan = plan_purchase(task, context, browser, ask)
    spec = evidence.parse(task, plan["relation"], [r["title"] for r in refs])
    log["suggested_mode"] = plan["mode"]
    plan["mode"] = semantics36.decide_mode(task, plan["mode"])
    log.update(
        plan=plan,
        relation=spec.relation,
        requirements=spec.record(),
        routes=routes(task, spec, refs, plan),
        checks={},
        attributes={},
        steps=[],
        forecasts=[],
        primary=[],
        alternatives=[],
        facts=[roles35.details(r) for r in refs],
    )
    pool = collect(task, spec, context, refs, arm, browser, ask, log)
    log["observed"] = len(pool)
    checks = [check_card(spec, refs, c) for c in pool]
    log["screen"] = [dict(url=c["url"], **v) for c, v in zip(pool, checks, strict=True)]
    filtered = [c for c, v in zip(pool, checks, strict=True) if v["admissible"]]
    selected = agency38.shortlist(task, context, filtered, log, browser, ask)
    offers = {}
    for i, card in enumerate(selected, 1):
        item = browser.inspect(int(card["site"]), card["slot"])
        if item["url"] != card["url"]:
            raise ValueError("changed listing")
        key = f"r{i}"
        offers[key] = dict(item, store=card["site"])
        check = assess(task, spec, refs, item)
        log["checks"][key] = check
        log["attributes"][key] = roles35.details(item)
        step = log["steps"][card["step"]]
        step["keys"].append(key)
        step["opened"] += 1
        step["added"] += int(check["status"] == "supported")
    return review(task, spec, context, offers, log, browser, ask)
