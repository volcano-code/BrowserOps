"""Match an observed reference across stores. Other goals keep the R41.1 controller."""

from __future__ import annotations

import math
import re
from urllib.parse import urlsplit

from browserops_agent import entity42 as e
from evals.miniwob import (
    agency38,
    agency39,
    intent41,
    native32,
    native35,
    planning33,
    planning35,
    rank37,
    research31,
    run42,
)

_EXACT = re.compile(
    r"\b(?:identical|same (?:product|item|model|variant|version)|this exact)\b", re.I
)
_OTHER = re.compile(
    r"\b(?:other (?:sellers|shops|stores|retailers)|elsewhere|outside the "
    r"(?:source|reference)|other than|besides|another (?:shop|store)|remaining stores|"
    r"exclude the source|different (?:sellers|stores|shops))\b",
    re.I,
)
_REVIEW = (
    "Compare each listing independently to the reference. Match only the same product "
    "and variant across sellers. Model numbers, editions, capacity and dimensions matter. "
    "Equivalent wording or punctuation is acceptable. Do not accept another device just "
    "because it fits, a bundle in place of a single item, or a related accessory. "
    "Return eligible for the same variant, different for a mismatch and unknown if "
    "unsupported. Several listings or none may match. Do not infer from ordering."
)


def supports(task):
    refs = native35.references(task)
    if len(refs) != 1:
        return False
    body = intent41.normalize(task.replace(refs[0], " " + refs[0] + " "))[0].replace(refs[0], " ")
    return bool(
        _EXACT.search(body)
        and _OTHER.search(body)
        and not re.search(
            r"\b(?:cheapest|lowest|minimum|under|maximum|below|above|budget|price|prices|"
            r"shipping|delivery|used|refurbished|instead|replacement|alternative|compatible with|"
            r"either|or similar|only (?:titles?|product titles?))\b|[€$£]",
            body,
            re.I,
        )
    )


def queries(title, plan):
    """Prefer a grounded planner phrase. A second pass can recover shortened titles."""

    def words(text):
        return re.findall(r"[^\W_]+", text.casefold())

    parts = words(title)
    allowed = set(parts)
    anchor = " ".join(dict.fromkeys(t for t in words(plan["query"]) if t in allowed))
    literal = " ".join(dict.fromkeys(t for t in parts if t not in e.STOP))[:155].strip()
    if not literal:
        literal = " ".join(parts)[:155] or "product"
    first = anchor[:80] or literal
    second = literal if first != literal else ""
    return first, second


def collect(browser, ref, plan, log):
    first, second = queries(ref["title"], plan)
    cards = {}
    history = []
    start = str(plan["first"])
    for shop in dict.fromkeys([start, *map(str, native32.SHOPS)]):
        agency38.observe(browser, shop, first, False, log, history, cards)
        origin = urlsplit(native32.SHOPS[int(shop)]).netloc
        if origin != urlsplit(ref["url"]).netloc and second:
            agency38.observe(browser, shop, second, False, log, history, cards)
    log["observed"] = len(cards)
    return [c for c in cards.values() if urlsplit(c["url"]).netloc != urlsplit(ref["url"]).netloc]


def rerank(title, cards, arm):
    profile = {run42.SIMPLE: "dense", run42.LEXICAL: "lexical"}.get(arm, "full")
    model = e.load(profile)
    cosines = [0.0] * len(cards)
    if cards and profile != "lexical":
        root, *vecs = rank37.vectors([title[:240], *[c["title"][:240] for c in cards]])
        cosines = [math.fsum(a * b for a, b in zip(root, v, strict=True)) for v in vecs]
    result = []
    for card, sim in zip(cards, cosines, strict=True):
        values = e.features(title, card["title"], sim)
        outcome = e.decide(values, model, raw=arm == run42.RAW, fixed=arm == run42.FIXED)
        result.append(dict(card=card, **outcome, similarity=round(sim, 7)))
    return sorted(result, key=lambda x: -x["probability"])


def confirm(task, context, review, browser, ask):
    if not review:
        return {}
    data = dict(
        task=task,
        reference=context,
        offers={k: [v["title"][:240], v.get("description", "")[:200]] for k, v in review.items()},
    )
    choice = planning33.enum("eligible", "different", "unknown")
    return ask(
        planning33.request(_REVIEW, data, dict.fromkeys(review, choice)),
        "challenge",
        browser.used,
        "",
    )


def research(goal, arm, browser, ask, log):
    if arm not in run42.ARMS[1:]:
        raise ValueError("unknown strategy")
    task = research31.brief(goal)
    if not supports(task):
        log["controller"] = "intent41"
        return intent41.research(goal, intent41.NAME, browser, ask, log)
    ref = browser.reference(native35.references(task)[0])
    context = [
        dict(
            title=ref["title"][:215],
            description=ref.get("description", "")[:250],
            price=ref["price"],
            attributes=planning35.fact_view(ref),
        )
    ]
    plan = agency39.plan_purchase(task, context, browser, ask)
    log.update(
        controller="entity42",
        relation="same",
        plan=plan,
        route="entity",
        route_reason="cross_store",
        guard=arm != run42.SIMPLE,
        steps=[],
        checks={},
        decisions_by_offer={},
        requirements=dict(relation="same", other_store=True),
    )
    cards = collect(browser, ref, plan, log)
    ranked = rerank(ref["title"], cards, arm)
    log["pool"] = [
        dict(
            url=x["card"]["url"],
            probability=x["probability"],
            raw=x["raw"],
            action=x["action"],
            similarity=x["similarity"],
        )
        for x in ranked
    ]
    keep = {}
    review = {}
    details = {}
    # Budget and provenance are enforced before asking a model to compare opened products.
    for candidate in ranked:
        if candidate["action"] == "reject":
            continue
        if len(details) >= 10 or browser.used + 5 > run42.p.ACTIONS:
            break
        card = candidate["card"]
        item = browser.inspect(int(card["site"]), card["slot"])
        if item["url"] != card["url"] or item["title"] != card["title"]:
            raise ValueError("listing changed during inspection")
        k = f"r{len(details) + 1}"
        details[k] = item
        log["checks"][k] = dict(
            conflicts=[],
            required_missing=[],
            probability=candidate["probability"],
            action=candidate["action"],
        )
        if candidate["action"] == "accept":
            keep[k] = item
        else:
            review[k] = item
    votes = confirm(task, context, review, browser, ask)
    if set(votes) != set(review):
        raise ValueError("incomplete identity review")
    log["challenge"] = votes
    urls = []
    for k, item in details.items():
        accept = k in keep or votes.get(k) == "eligible"
        log["decisions_by_offer"][k] = "accepted" if accept else "review"
        if accept:
            urls.append(item["url"])
    if len(urls) != len(set(urls)) or any(
        urlsplit(u).netloc == urlsplit(ref["url"]).netloc for u in urls
    ):
        raise ValueError("invalid cross-shop submission")
    return browser.submit(urls)
