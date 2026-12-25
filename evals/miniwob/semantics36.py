"""Check the requested purchase, relation and price against observed product evidence."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from evals.miniwob import attributes35 as attrs
from evals.miniwob import budget35, constraints34, recovery34, roles35

_SOFT = re.compile(r"\b(?:preferably|ideally|if possible|nice to have|i prefer|prefer)\b")
_GROUP = re.compile(
    r"\b(?:per|each|every) (?:different |available |possible )?"
    r"(?:capacity|size|variant|version|model|brand|type|category|colou?r|"
    r"length|speed|frequency|wattage|storage|group|configuration|shop|store)\b"
)
_PRICE = re.compile(
    r"\b(?:cheapest|least expensive|lowest[- ](?:priced?|cost)|minimum price|"
    r"most affordable|best price|inexpensive as possible|cheaper than all)\b"
)
_UNIT = re.compile(
    r"\b(\d+)\s*gb\s+(?:(?:ram|memory)\s+)?(?:(?:per |each )?(?:sticks?|modules?|dimms?)|each)\b"
)
_BACKUP = re.compile(r"\b(?:backup|back up|dump|clone|copy all)\b")
_PORT = (
    r"(?:mini[ -]?(?:dp|displayport)|hdmi|usb[ -]?(?:type[ -]?)?[abc]|"
    r"(?:display[ -]?port|dp)|dvi|vga|thunderbolt)"
)
_ARROW = re.compile(rf"\b({_PORT})\b\s*(?:-?to-?|→|->)\s*\b({_PORT})\b")


def _task(task):
    text = attrs._text(recovery34.isolate(task))
    # Preserve bounds written after a quantity instead of reading them as equality.
    quantity = r"\b(\d+(?:\.\d+)?\s*(?:[gmt]b|[kmg]?hz|inch(?:es)?|cm|mm|m|mp|w|mah))"
    text = re.sub(quantity + r" or (?:more|above|higher|larger|greater)\b", r"at least \1", text)
    return re.sub(quantity + r" or (?:less|below|lower|smaller|fewer)\b", r"at most \1", text)


def decide_mode(task: str, suggested: str) -> str:
    """Never split by incidental units such as 'per stick' or 'per second'."""
    text = _SOFT.split(_task(task))[0]
    group = bool(_GROUP.search(text))
    if _PRICE.search(text):
        return "lowest_per_group" if group else "lowest"
    if re.search(r"\b(?:all|every) (?:matching |the )?(?:offers|listings|products)\b", text):
        return "all"
    if suggested in ("lowest", "lowest_per_group") and re.search(
        r"\b(?:cheap|affordable|budget-friendly|low cost|save money)\b", text
    ):
        return "lowest_per_group" if group else "lowest"
    return "all"


def _role(text):
    head = re.split(
        r"\b(?:for (?:this|my|that|a|an|the)|compatible with|to connect|"
        r"with this|to this|on which)\b",
        text,
    )[0]
    if re.search(r"\b(?:cables?|adapters?|adaptors?|converters?|cords?|leads?)\b", head):
        return "cable"
    if re.search(r"\b(?:coolers?|heatsinks?)\b", head) and not re.search(
        r"\bwith (?:a )?(?:\w+ )?cooler", head
    ):
        return "cooler"
    if re.search(r"\b(?:motherboards?|mainboards?|[a-z-]*atx|[a-z-]*itx)\b", head):
        return "board"
    if re.search(r"\b(?:cpu|processor)s?\b", head):
        return "cpu"
    if _UNIT.search(head):
        return "ram"
    kinds = attrs._spec(head).get("kind", [])
    return kinds[0] if len(kinds) == 1 else ""


def _port(text):
    token = re.sub(r"[ -]|type", "", text)
    return {"dp": "displayport", "minidp": "minidisplayport"}.get(token, token)


def _ports(text):
    return {_port(t) for t in re.findall(rf"\b{_PORT}\b", text)}


def _fit(key, left, right, support, conflict, missing):
    a, b = set(left.get(key, [])), set(right.get(key, []))
    if a & b:
        support.append(key + " " + ",".join(sorted(a & b)))
    elif a and b and len(a) == len(b) == 1:
        conflict.append(key + " mismatch")
    else:
        missing.append(key)


def _compatible(text, role, ref, item, support, conflict, missing):
    """Require evidence of the relevant connection, not a coincidental shared field."""
    src = roles35.details(ref)
    dst = roles35.details(item)
    title = attrs._text(item.get("title", ""))
    source = attrs._text(ref.get("title", "") + " " + ref.get("description", ""))
    if _BACKUP.search(text):
        if re.search(r"\b(?:external|portable)\b", text) and not re.search(
            r"\b(?:external|portable)\b", title + " " + attrs._text(item.get("description", ""))
        ):
            missing.append("external storage")
        a, b = src.get("capacity_gb", []), dst.get("capacity_gb", [])
        if len(a) != 1 or len(b) != 1:
            missing.append("storage capacity")
        elif b[0] < a[0]:
            conflict.append("destination too small")
        else:
            support.append("destination capacity sufficient")
    elif role == "cable":
        ports = _ports(title)
        needed = _ports(text)
        if needed <= ports and ports & _ports(source) and _role(title) == "cable":
            support.append("matching connector")
        else:
            missing.append("cable endpoints")
    elif role in ("cpu", "cooler") or (role == "board" and "cpu" in src.get("kind", [])):
        _fit("socket", src, dst, support, conflict, missing)
    elif role == "ram" or (role == "board" and "ram" in src.get("kind", [])):
        _fit("ddr", src, dst, support, conflict, missing)
    else:
        protocols = (set(src.get("interface", [])) & set(dst.get("interface", []))) - {"m.2"}
        if protocols and role in ("ssd", "hdd", "charger", "board"):
            support.append("interface " + ",".join(sorted(protocols)))
        else:
            missing.append("compatibility")


def _numbers(task, item, support, conflict, missing):
    """Test explicit scalar constraints only when a single value is unambiguous."""
    norm = constraints34._norm(_UNIT.sub("module", task))
    title = constraints34._facts(constraints34._norm(item.get("title", "")))
    body = constraints34._facts(constraints34._norm(item.get("description", "")))
    conditions = list(constraints34._values(norm))
    for field, expected, op in conditions:
        if field not in ("camera", "length", "power", "battery", "frequency", "modules", "ports"):
            continue
        if sum(k == field for k, *_ in conditions) != 1:
            continue
        values = title.get(field) or body.get(field, set())
        if len(values) != 1:
            missing.append(field)
        elif op(next(iter(values)), expected):
            support.append(field + " " + str(expected))
        else:
            conflict.append(field + " restriction")


def assess(task: str, relation: str, references: list[dict], item: dict) -> dict:
    """Return explicit conflicts, missing facts and support separately."""
    text = _task(task)
    hard = _SOFT.split(text)[0]
    title = attrs._text(item.get("title", ""))
    role, kind = _role(hard), _role(title)
    facts = roles35.details(item)
    support: list[str] = []
    conflict: list[str] = []
    missing: list[str] = []
    if (
        role
        and kind
        and role != kind
        and role in ("cpu", "ram", "cable", "cooler", "board", "ssd", "hdd")
    ):
        conflict.append(f"requested {role}, observed {kind}")
    if role == "cable":
        if not kind:
            missing.append("cable role")
        wanted = _ARROW.search(hard)
        pair = _ARROW.search(title)
        if (
            wanted
            and pair
            and tuple(map(_port, pair.groups())) != tuple(map(_port, wanted.groups()))
            and not re.search("bidirectional|bi-directional", title)
        ):
            conflict.append("wrong connector direction")
    if unit := _UNIT.search(hard):
        gb = facts.get("module_gb")
        if gb is None:
            missing.append("per-module capacity")
        elif not constraints34._comparison(hard[: unit.start()].strip())(gb, int(unit[1])):
            conflict.append("per-module capacity mismatch")
        else:
            support.append(f"module {gb} GB")
    _, rejected = budget35.filter_prices(
        budget35.limits(hard), {"v": item.get("price")}, {"v": "+"}
    )
    if rejected:
        conflict.append(rejected["v"])
    if relation == "direct":
        _numbers(hard, item, support, conflict, missing)
    for ref in references or [None]:
        if (
            relation in ("compatible", "substitute")
            and ref
            and item.get("url")
            and item["url"] == ref.get("url")
        ):
            conflict.append("reference itself")
        if relation == "compatible" and ref:
            _compatible(hard, role or kind, ref, item, support, conflict, missing)
            continue
        record = attrs.compare(_UNIT.sub("memory module", hard), relation, ref, item)
        support.extend(record["support"])
        conflict.extend(record["conflicts"])
        missing.extend(record["missing"])
        if ref and re.search(r"\b(?:same|identical|equal) (?:screen )?size\b", hard):
            inches = roles35.details(ref).get("inches")
            if not inches or not facts.get("inches"):
                missing.append("screen size")
            elif facts["inches"] != inches:
                conflict.append("screen size mismatch")
            else:
                support.append("same screen size")
                # Older extraction omits diagonal, the sole attribute of some displays.
                if "reference" in record["missing"] and relation == "substitute":
                    missing.remove("reference")
    status = "conflict" if conflict else "supported" if support and not missing else "unknown"
    return dict(
        status=status,
        support=list(dict.fromkeys(support)),
        conflicts=list(dict.fromkeys(conflict)),
        missing=list(dict.fromkeys(missing)),
    )


def _extreme(text):
    if re.search(r"\b(?:fastest|highest|maximum) (?:sequential )?(read|write)\b", text):
        return ("read_mbs" if "read" in text else "write_mbs"), max
    if re.search(r"\b(?:largest|biggest|smallest|highest capacity|most storage)\b", text):
        key = "inches" if re.search(r"\b(?:monitor|screen|display|tv)s?\b", text) else "capacity_gb"
        return key, min if "smallest" in text else max
    return "", max


def _group(text, item, vote):
    title = constraints34._norm(item["title"])
    desc = constraints34._norm(item.get("description", ""))
    _, dimension = constraints34._goal(text, {}, dict(mode="lowest_per_group"))
    if re.search(r"\b(?:each|every|per) (?:available )?size\b", text):
        dimension = "storage" if attrs.extract(item).get("capacity_gb") else "length"
    return constraints34._group(dimension or "label", title, desc, vote)


def resolve(
    task: str, mode: str, offers: dict[str, dict], votes: dict[str, str], checks: dict[str, dict]
) -> tuple[list[str], dict]:
    """Only caller-supplied inspected details are eligible. Price ties survive."""
    if mode not in ("lowest", "all", "lowest_per_group"):
        raise ValueError("unknown mode")
    text = constraints34._norm(_task(task))
    rejected: dict[str, str] = {}
    groups = {}
    prices = {}
    metrics = {}
    field, optimum = _extreme(_SOFT.split(text)[0])
    limits = budget35.limits(_SOFT.split(text)[0])
    for key, item in offers.items():
        check = checks.get(key, {})
        vote = str(votes.get(key, "")).strip().casefold()
        if (
            not item.get("url")
            or not item.get("title")
            or check.get("status") not in ("unknown", "supported")
            or check.get("conflicts")
        ):
            rejected[key] = "conflict or missing observation"
        elif vote in constraints34._IGNORE or (mode != "lowest_per_group" and vote != "+"):
            rejected[key] = "review"
        else:
            if mode != "all" or limits:
                try:
                    price = Decimal(str(item.get("price", "")))
                except InvalidOperation:
                    price = Decimal("NaN")
                if (
                    not price.is_finite()
                    or price < 0
                    or not all(op(price, limit) for op, limit in limits)
                ):
                    rejected[key] = "price"
                    continue
                prices[key] = price
            group = _group(text, item, vote) if mode == "lowest_per_group" else "*"
            if not group:
                rejected[key] = "unobserved group"
                continue
            groups[key] = group
            if field:
                value = roles35.details(item).get(field, [])
                if field == "inches" and value:
                    metrics[key] = Decimal(value)
                elif len(value) == 1:
                    metrics[key] = Decimal(str(value[0]))
    selected = []
    urls = []
    for key, group in groups.items():
        members = [k for k, g in groups.items() if group == g]
        known = [metrics[k] for k in members if k in metrics]
        if known:
            best = optimum(known)
            members = [k for k in members if metrics.get(k) == best]
        url = offers[key]["url"]
        if key not in members:
            rejected[key] = "not observed optimum"
        elif mode != "all" and prices[key] != min(prices[k] for k in members):
            rejected[key] = "higher price"
        elif url in urls:
            rejected[key] = "duplicate URL"
        else:
            urls.append(url)
            selected.append(key)
    return urls, dict(selected=selected, rejected=rejected, groups=groups)
