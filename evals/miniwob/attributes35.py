"""Observed product evidence, extracted independently of store names and reference URLs.

The relation verdict checks specific claims visible in the two descriptions. A shared
socket, for example, is evidence of mechanical fit, not proof of firmware support.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_SOCKET = re.compile(
    r"\b(?:lga[ -]?\d{3,5}(?:-\d)?|am\d\+?|fm\d\+?|"
    r"(?:s?tr|sp|swrx|strx)\d{1,3})(?![a-z0-9])"
)
_DDR = re.compile(r"\b(?:lp)?ddr[ -]?[2-9]x?\b")
_INTERFACE = re.compile(
    r"\b(?:pci[ -]?(?:e|express)(?=\d|\b)|usb[ -]?(?:type[ -]?)?[abc]\b|"
    r"nvme\b|sata(?=\d|\b)|thunderbolt(?=\d|\b)|"
    r"display[ -]?port\b|hdmi\b|bluetooth\b|m\.2\b)"
)
_COLOR = re.compile(
    r"\b(?:black|white|gray|silver|blue|red|orange|gold|brown|green|purple|"
    r"violet|pink|yellow|cyan|beige|ivory|graphite|metallic)\b"
)
_NUM = r"\d+(?:\.\d+)?"
_RATE = r"[mg]b\s*(?:/\s*s(?:ec)?|ps)\b"
_RW = re.compile(
    r"\b(?:r\s*/\s*w|read\s*/\s*write)\s*[:=-]?\s*("
    + _NUM
    + r")\s*("
    + _RATE
    + r")?\s*[/|,]\s*("
    + _NUM
    + r")\s*("
    + _RATE
    + r")"
)
_SPEED = re.compile(
    r"\b(read|write)\s*(?:speed\s*)?(?:[:=-]\s*)?(?:up to\s*)?("
    + _NUM
    + r")\s*("
    + _RATE
    + r")|("
    + _NUM
    + r")\s*("
    + _RATE
    + r")\s*(read|write)\b"
)
_CAP = re.compile(
    r"(?<![\w.])(?:(\d{1,2})\s*x\s*)?(" + _NUM + r")\s*([gmt])b"
    r"(?:\s*x\s*(\d{1,2}))?\b(?!\s*(?:/\s*s|cache|buffer))"
)
_CLOCK = re.compile(r"(?<![\w.])(" + _NUM + r")\s*([gm])hz\b")
_MODEL = re.compile(r"\b(?:[a-z]{1,7}-?\d{2,8}[a-z]{0,4}|\d{3,5}[a-z]{1,3})\b")
_KINDS = {
    "board": "motherboards?|mainboards?|boards?",
    "cpu": "cpus?|processors?",
    "cooler": "coolers?|heatsinks?",
    "ram": "ram|dram|dimm|sodimm|memory kit",
    "ssd": "ssds?|solid state drive[s]?",
    "hdd": "hdds?|hard (?:drives?|disks?)",
    "gpu": "gpus?|graphics cards?",
    "keyboard": "keyboards?",
    "mouse": "mice|mouse",
    "case": "cases?|chassis",
    "monitor": "monitors?",
    "laptop": "laptops?|notebooks?",
    "watch": "(?:smart *)?watches|(?:smart *)?watch",
    "phone": "(?:smart *)?phones?",
    "tablet": "tablets?",
    "charger": "chargers?",
    "cable": "cables?",
    "strap": "straps?|watch *bands?",
    "printer": "printers?",
    "camera": "cameras?",
}


def _text(raw):
    raw = unicodedata.normalize("NFKC", _URL.sub(" ", raw or ""))
    # Distinguish bit rates before case folding. Never present them as byte rates.
    raw = re.sub(r"[gGmM]b\s*(?:/\s*s(?:ec)?|ps)\b", " bits/s", raw)
    text = raw.casefold().replace("×", "x")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"\bgrey\b", "gray", text)
    text = re.sub(r"\b([gmt])(?:ega|iga|era)bytes?\b", r"\1b", text)
    return " ".join(text.split())


def _number(value, scale):
    n = Decimal(value) * Decimal(scale)
    return int(n) if n == int(n) else float(n)


def _gb(match):
    count = int(match[1] or match[4] or "1")
    return _number(match[2], Decimal({"t": "1000", "g": "1", "m": "0.001"}[match[3]]) * count)


def _mbs(number, unit):
    return _number(number, 1000 if unit.startswith("g") else 1)


def _connector(value):
    norm = re.sub("[ -]", "", value).replace("pciexpress", "pcie")
    return "usb-" + norm[-1] if norm.startswith("usb") else norm


def _spec(text):
    found: dict[str, list] = {}

    def add(key, value):
        if value not in found.setdefault(key, []):
            found[key].append(value)

    for key, pattern in _KINDS.items():
        if re.search(r"\b(?:" + pattern + r")\b", text):
            add("kind", key)
    if "kind" not in found and _DDR.search(text) and _CAP.search(text):
        add("kind", "ram")
    for key, regex in (("socket", _SOCKET), ("ddr", _DDR), ("color", _COLOR)):
        for token in regex.findall(text):
            add(key, re.sub("[ -]", "", token))
    for token in _INTERFACE.findall(text):
        add("interface", _connector(token))
    for m in _RW.finditer(text):
        add("read_mbs", _mbs(m[1], m[2] or m[4]))
        add("write_mbs", _mbs(m[3], m[4]))
    for m in _SPEED.finditer(_RW.sub(" ", text)):
        add((m[1] or m[6]) + "_mbs", _mbs(m[2] or m[4], m[3] or m[5]))
    for m in _CAP.finditer(text):
        add("capacity_gb", _gb(m))
    for m in _CLOCK.finditer(text):
        add("clock_mhz", _number(m[1], 1000 if m[2] == "g" else 1))
    names = text
    for field in (_SOCKET, _DDR, _CAP, _RW, _SPEED, _CLOCK, _INTERFACE):
        names = field.sub(" ", names)
    for token in _MODEL.findall(names):
        if not re.fullmatch(
            r"(?:\d+(?:mm|gb|tb|mb|gbs|hz|mah|mhz|ghz|rpm|w|nm|mp|dpi|ms)|"
            r"(?:usb|sata|pcie|gen|hdmi|wifi|core|socket)\d+)",
            token,
        ):
            add("model", token.replace("-", ""))
    return {k: sorted(v)[:6] for k, v in found.items()}


def extract(item: dict) -> dict:
    """Normalize visible attributes. Each value is traceable to its source field."""
    out: dict = {}
    provenance = {}
    for src in ("title", "description"):
        for field, values in _spec(_text(item.get(src, ""))).items():
            if field not in out:
                out[field] = values
                provenance[field] = src
    if out:
        out["source"] = provenance
    return out


def _direct(task, observed, support, conflicts, missing):
    # Only use explicit constraints. Avoid reading a reference's requirements
    # as a specification of the requested accessory.
    for m in _CAP.finditer(task):
        if len(_CAP.findall(task)) != 1:
            break
        target = _gb(m)
        values = observed.get("capacity_gb", [])
        before = task[: m.start()].strip()
        if re.search(r"(at least|minimum(?: of)?|or more than|>=)$", before):
            op = ">="
            matched = any(v >= target for v in values)
        elif re.search(r"(at most|maximum(?: of)?|up to|<=)$", before):
            op = "<="
            matched = any(v <= target for v in values)
        elif re.search(r"(under|over|than|below|above|[<>])$", before):
            continue
        else:
            op = "="
            matched = target in values
        if not values:
            missing.append("capacity_gb")
        elif matched:
            support.append(f"capacity_gb{op}{target}")
        elif len(values) == 1:
            conflicts.append(f"capacity_gb {values[0]} fails {op}{target}")

    positive, *negative = re.split(r"\b(?:not|excluding|except|without|other than)\b", task)
    want = set(_COLOR.findall(positive))
    avoid = set(_COLOR.findall(" ".join(negative)))
    colors = set(observed.get("color", []))
    if want or avoid:
        if not colors:
            missing.append("color")
        elif colors <= avoid or want and not colors & want:
            conflicts.append(f"color {sorted(colors)}")
        elif not colors & avoid:
            support.append(f"color {sorted(colors)}")
    requested = _spec(positive)
    # Treat an explicit single product category as a constraint, but do not
    # infer that every incidental noun in a long title is a product class.
    if (
        len(requested.get("kind", [])) == len(observed.get("kind", [])) == 1
        and requested["kind"] != observed["kind"]
        and observed["source"]["kind"] == "title"
        and observed["kind"][0] not in {"case", "camera"}
    ):
        conflicts.append("target kind " + requested["kind"][0])
    for field in ("socket", "ddr", "interface", "model"):
        desired = requested.get(field, [])
        if not desired:
            continue
        actual = observed.get(field, [])
        common = sorted(set(desired) & set(actual))
        if common:
            support.append(f"{field} {common[0]}")
        elif field == "model" and _model_match(desired, actual)[1]:
            conflicts.append(f"{field} {actual} vs {desired}")
        elif actual and field in ("socket", "ddr") and not negative:
            conflicts.append(f"{field} {actual} vs {desired}")
        else:
            missing.append(field)


def _model_match(left, right):
    """Return corroborated identifiers, plus differences in a recognizable series."""
    common = sorted(set(left) & set(right))
    mismatch = bool(
        not common
        and len(left) == len(right) == 1
        and re.sub(r"\d+", "", left[0]) == re.sub(r"\d+", "", right[0])
    )
    return common, mismatch


def compare(task: str, relation: str, reference: dict | None, item: dict) -> dict:
    """Assess the specific relationship; do not manufacture facts for missing specs."""
    if relation not in {"direct", "same", "compatible", "substitute"}:
        raise ValueError("unknown product relation")
    support: list[str] = []
    conflicts: list[str] = []
    missing: list[str] = []
    task = _text(task)
    ref = extract(reference or {})
    product = extract(item)

    def shared(key, *, strict=True, minimum=False):
        a, b = ref.get(key, []), product.get(key, [])
        if not a or not b:
            missing.append(key)
            return
        if minimum and (len(a) != 1 or len(b) != 1):
            missing.append(key)
            return
        overlap = sorted(set(a) & set(b))
        if overlap or (minimum and b[0] >= a[0]):
            support.append(f"{key} {b[0] if minimum else overlap[0]}")
        elif strict and (minimum or len(a) == len(b) == 1):
            conflicts.append(f"{key} {b} vs {a}")
        else:
            missing.append(key)

    kind = product.get("kind", [])
    origin = ref.get("kind", [])
    if relation == "direct":
        _direct(task, product, support, conflicts, missing)
    elif not ref:
        missing.append("reference")
    elif relation == "compatible":
        explicit = _spec(re.split(r"\b(?:for this|for the|with this|to this)\b", task)[0])
        targets = set(explicit.get("kind", []))
        if len(targets) == len(kind) == 1 and not targets.intersection(kind):
            conflicts.append(f"target {kind[0]} vs {next(iter(targets))}")
        if re.search(r"\b(?:color|colour|visual|aesthetic)\b", task):
            shared("color")
        types = set(kind) | set(origin)
        cpu_board = {"cpu", "board"} <= types
        ram_board = {"ram", "board"} <= types
        if cpu_board or "socket" in ref and "socket" in product:
            shared("socket")
        if ram_board or "ddr" in ref and "ddr" in product and not cpu_board:
            shared("ddr")
        if "interface" in ref and not cpu_board and not ram_board and not support:
            # Matching the M.2 shape alone does not prove the protocol matches.
            overlap = set(ref["interface"]) & set(product.get("interface", []))
            if overlap == {"m.2"}:
                missing.append("protocol")
            else:
                shared("interface", strict=False)
        if not (support or conflicts or missing):
            missing.append("compatibility")
    else:
        same = relation == "same"
        if len(kind) == len(origin) == 1 and kind != origin:
            conflicts.append(f"kind {kind[0]} vs {origin[0]}")
        codes, diff = _model_match(ref.get("model", []), product.get("model", []))
        if same:
            if codes:
                support.append("model " + codes[0])
            elif diff:
                conflicts.append("different model")
            else:
                missing.append("model")
        storage = bool(set(origin) & {"ram", "ssd", "hdd"})
        if (storage and "capacity_gb" in ref) or "capacity" in task:
            shared("capacity_gb", minimum=not same and "exactly" not in task)
        if same:
            for key in ("socket", "ddr", "color"):
                if key in ref and key in product:
                    shared(key)
        else:
            if re.search(r"\b(speed|performance|read|write|faster)\b", task):
                speeds = [k for k in ("read_mbs", "write_mbs", "clock_mhz") if k in ref]
                if not speeds:
                    missing.append("speed")
                for k in speeds:
                    shared(k, minimum=True)
            if "interface" in ref and "interface" in task:
                shared("interface", strict=False)
            if (
                codes
                and set(ref["model"]) == set(product["model"])
                and all(
                    ref.get(k) == product.get(k)
                    for k in ("kind", "capacity_gb", "read_mbs", "write_mbs", "color")
                )
            ):
                conflicts.append("same model as reference")
    status = "conflict" if conflicts else "supported" if support and not missing else "unknown"
    return dict(status=status, support=support, conflicts=conflicts, missing=missing)
