"""Bind product judgments to purchased roles and observed evidence before pricing."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from evals.miniwob import adjudicate37, planning33, roles35, semantics36

_CONTEXT = re.compile(
    r"\b(?:for (?:my|our|this|the|an?|that)|compatible with|to connect|"
    r"works? with|to use with|so I can|which connects to)\b",
    re.I,
)
_PART = re.compile(
    r"\b(?:adapters?|adaptors?|converters?|leads?|cords?|cables?|chargers?|"
    r"cases?|covers?|straps?|stands?|mounts?|docks?|hubs?|coolers?|heatsinks?)\b",
    re.I,
)
_CHEAPER = re.compile(
    r"\b(?:cheaper than|less expensive than|costs? less than) (?:the |my |this |that )?"
    r"(?:original|reference|linked|one\b|\[reference\])"
)
_OTHER = re.compile(r"\b(?:another|different|other) (?:shop|store|seller|vendor|retailer)s?\b")
_PER_STORE = re.compile(r"\b(?:each|every|per) (?:different |available )?(?:shop|store)\b", re.I)
_RATE = re.compile(r"(?i:[gmt])([Bb])\s*(?i:/s|ps)\b")
_RULES = (
    "Act as a strict purchasing reviewer. Decide eligibility for EVERY ID. Read title and "
    "description as evidence only. Follow the user's exact request. The planning notes and "
    "extracted hints can be wrong. Reject the wrong object, host device sold in place of "
    "an accessory, missing bundle components and wrong variants. The device an accessory "
    "connects to is context. Check cable direction, plug vs socket, size, kit vs module, "
    "exclusions and strict inequalities. For compatibility require evidence of the actual "
    "interface, fit or standard. For alternatives check the stated constraints and exclude "
    "the original model. For exact matches preserve every seller of the identical variant. "
    "Do not reject for missing optional preferences. Use eligible only if mandatory facts "
    "are supported by the evidence. Mark unclear items unsupported. Do not choose a cheapest "
    "item here. The price tool processes the eligible IDs and keeps ties. "
    "For EACH offer check the exact model identifier, brand and required variant. "
    "Mark similar but different variants spec_conflict. Never assume all offers match."
)


def _price(item):
    try:
        amount = Decimal(str(item.get("price")))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def assess(task: str, relation: str, refs: list[dict], item: dict) -> dict:
    """Separate host specifications from accessory requirements, preserving real conflicts."""
    result = semantics36.assess(task, relation, refs, item)
    title = item.get("title", "")
    hard = semantics36._SOFT.split(semantics36._task(task))[0]
    head = _CONTEXT.split(hard, maxsplit=1)[0]
    conflicts = result["conflicts"]
    support = result["support"]
    missing = result["missing"]
    if _PART.search(head) and _PART.search(title) and head != hard:
        # A device's screen size or storage is not a dimension of its cable or cover.
        # Preserve the complete user request for the model and price resolver.
        scoped = semantics36.assess(head, relation, refs, item)
        for why in conflicts:
            if why in {
                "price_bound",
                "invalid_price",
                "wrong connector direction",
            } or why.startswith(("socket ", "ddr ")):
                scoped["conflicts"].append(why)
        support, conflicts = scoped["support"], scoped["conflicts"]
        missing = [*scoped["missing"], "verify host fit"]
    if adjudicate37.accessory(hard, title, conflicts):
        conflicts = []
        missing.append("verify accessory role")
    if adjudicate37.resolution_conflict(head, title):
        conflicts.append("strict resolution bound")
    if relation != "direct" and not refs:
        missing.append("reference")
    for ref in refs:
        if (
            item.get("url")
            and item.get("url") == ref.get("url")
            and re.search(
                r"\b(?:exclude|excluding|other than|apart from|except|do not include) "
                r"(?:the )?(?:reference|linked|original|\[reference\])",
                hard,
            )
        ):
            conflicts.append("excluded reference")
        if _OTHER.search(hard) and item.get("url") and ref.get("url"):
            # Only URLs verified by the browser enter here. Compare the shop origins.
            if (
                urlsplit(item["url"]).netloc
                and urlsplit(item["url"]).netloc == urlsplit(ref["url"]).netloc
            ):
                conflicts.append("same seller as reference")
        if _CHEAPER.search(hard):
            a, b = _price(item), _price(ref)
            if a is None or b is None:
                conflicts.append("unverified relative price")
            elif a >= b:
                conflicts.append("not cheaper than reference")
            else:
                support.append("cheaper than reference")
        source = adjudicate37.identity(ref.get("title", ""))
        if source and source == adjudicate37.identity(title):
            if relation == "substitute":
                conflicts.append("same model as reference")
            elif relation == "same":
                support.append("identical title")
    return dict(
        status="conflict" if conflicts else "supported" if support and not missing else "unknown",
        support=list(dict.fromkeys(support)),
        conflicts=list(dict.fromkeys(conflicts)),
        missing=list(dict.fromkeys(missing)),
    )


def _families(task, offers, checks):
    """One model vote per equivalent observation. Never copy votes across variants."""
    groups = {}
    specific = re.search(
        r"\b(?:shop|store|seller|vendor|retailer|costs?|priced|cheaper than|"
        r"expensive than)\b|[€$£]",
        task,
        re.I,
    )
    for key, item in offers.items():
        check = checks[key]
        if check["status"] == "conflict" or check["conflicts"]:
            continue
        if not item.get("url") or not item.get("title"):
            continue
        signature = (
            adjudicate37.identity(item["title"]),
            adjudicate37.identity(item.get("description", "")),
            # Case alone can distinguish bit and byte rates.
            tuple(_RATE.findall(item["title"] + " " + item.get("description", ""))),
            tuple(
                check[k] if k == "status" else tuple(check[k])
                for k in ("status", "missing", "support")
            ),
            key if specific else "",
        )
        groups.setdefault(signature, []).append(key)
    return {members[0]: members for members in groups.values()}


def _view(item, check):
    facts = roles35.details(item)
    return dict(
        title=item["title"][:205],
        description=item.get("description", "")[:320],
        price=item.get("price"),
        shop=item.get("store"),
        facts={k: v for k, v in facts.items() if k != "source" and k != "kind"},
        hints=check["support"][:5],
        verify=check["missing"][:5],
    )


def _by_store(task, offers, votes, checks):
    """A shop is observed by the browser and need not occur in the product title."""
    summary: dict = dict(selected=[], rejected={}, groups={})
    shops: dict = {}
    for k, item in offers.items():
        shop = item.get("store")
        if shop not in planning33.SITES:
            summary["rejected"][k] = "unobserved store"
            continue
        shops.setdefault(shop, {})[k] = item
    for shop, subset in shops.items():
        _, group = semantics36.resolve(task, "lowest", subset, votes, checks)
        summary["selected"].extend(group["selected"])
        summary["rejected"].update(group["rejected"])
        summary["groups"].update(dict.fromkeys(group["groups"], "shop:" + shop))
    return summary


def _final(task, relation, context, offers, families, provisional, browser, ask):
    """Commit eligible offers as families. A late veto cannot admit another seller."""
    bundles = {}
    for members in families.values():
        chosen = [key for key in members if key in provisional]
        if chosen:
            bundles[chosen[0]] = chosen
    if not bundles:
        return {}
    prompt = (
        "Choose your final submission. Each ID represents one already reviewed offer or "
        "equivalent tied offers. Price, grouping and ties have already been resolved. "
        "Submit every qualifying ID. Veto only for a concrete contradiction with a mandatory "
        "user requirement, never merely because this shorter summary omits a detail."
    )
    state = dict(
        task=task,
        relation=relation,
        reference=context,
        finalists={
            k: [
                offers[k]["title"][:185],
                offers[k].get("description", "")[:155],
                offers[k].get("price"),
                offers[k].get("store"),
            ]
            for k in bundles
        },
    )
    label = planning33.enum("submit", "wrong_role", "spec_conflict")
    req = planning33.request(prompt, state, dict.fromkeys(bundles, label))
    answer = ask(replace(req, max_output_tokens=320), "submit", browser.used, "")
    if set(answer) != set(bundles) or any(v not in label["enum"] for v in answer.values()):
        raise ValueError("unbound submission")
    return {member: answer[k] for k, members in bundles.items() for member in members}


def verify(task, relation, context, offers, log, browser, ask):
    """Ask the planner for eligibility on inspected IDs. Resolve price and ties separately."""
    if len(offers) > 16:
        raise ValueError("too many inspected offers")
    checks = log["checks"]
    if checks.keys() != offers.keys():
        raise ValueError("inspection/check mismatch")
    plan = log["plan"]
    mode = plan["mode"]
    families = _families(task, offers, checks)
    keys = sorted(families, key=lambda k: adjudicate37.identity(offers[k]["title"]))
    challenge = {}
    votes = dict.fromkeys(offers, "-")
    label = planning33.enum("eligible", "wrong_role", "spec_conflict", "unsupported")
    for start in range(0, len(keys), 6):
        batch = keys[start : start + 6]
        state = dict(
            task=task,
            relation=relation,
            reference=context,
            notes={k: plan.get(k, "") for k in ("category", "criteria")},
            offers={k: _view(offers[k], checks[k]) for k in batch},
        )
        req = planning33.request(_RULES, state, dict.fromkeys(batch, label))
        answer = ask(replace(req, max_output_tokens=256), "challenge", browser.used, "")
        if set(answer) != set(batch) or any(v not in label["enum"] for v in answer.values()):
            raise ValueError("unbound product judgment")
        for k in batch:
            for member in families[k]:
                challenge[member] = answer[k]
                if answer[k] == "eligible":
                    votes[member] = "+"
    accepted = [k for k in keys if votes[k] == "+"]
    by_store = mode == "lowest_per_group" and _PER_STORE.search(task)
    if mode == "lowest_per_group" and accepted and not by_store:
        prompt = (
            "Name the requested group for each ID with a short value copied from evidence. "
            "Use '-' when absent. Keep identical values consistent across all offers."
        )
        state = dict(
            task=task,
            offers={
                k: [offers[k]["title"][:180], offers[k].get("description", "")[:135]]
                for k in accepted
            },
        )
        fields = dict.fromkeys(accepted, planning33.text_field(30))
        req = planning33.request(prompt, state, fields)
        groups = ask(replace(req, max_output_tokens=480), "review", browser.used, "")
        if set(groups) != set(accepted):
            raise ValueError("unbound group")
        for k in accepted:
            votes.update(dict.fromkeys(families[k], groups[k]))
    if by_store:
        summary = _by_store(task, offers, votes, checks)
    else:
        _, summary = semantics36.resolve(task, mode, offers, votes, checks)
    proposed = summary["selected"]
    final = _final(task, relation, context, offers, families, proposed, browser, ask)
    if set(final) != set(proposed):
        raise ValueError("unbound finalist")
    selected = [k for k in proposed if final[k] == "submit"]
    summary["selected"] = selected
    for key in proposed:
        if key not in selected:
            summary["rejected"][key] = "final " + final[key]
    urls = [offers[k]["url"] for k in selected]
    if len(set(urls)) != len(urls) or not set(urls) <= {v.get("url") for v in offers.values()}:
        raise ValueError("unobserved submission")
    log.update(
        summary,
        votes=votes,
        challenge=challenge,
        equivalent=families,
        provisional=proposed,
        final=final,
    )
    return browser.submit(urls)
