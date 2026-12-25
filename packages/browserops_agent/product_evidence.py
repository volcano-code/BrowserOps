"""Pure, observation-only product constraints. No catalogue, URLs or gold labels."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from decimal import Decimal

_CPU = re.compile(r"\b(?:ryzen\s+[3579]\s+|i[3579][ -])(\d{4,5}[a-z]{0,3})\b")
_SOCKET = re.compile(r"\b(?:lga[ -]?\d{3,5}|am[2-9])\b\+?")
_CAP = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([gt])b\b(?!\s*(?:/|cache|buffer|ram))")
_SKU = re.compile(r"\b[a-z]{1,7}[ -]?\d{3,7}[a-z]{0,3}\b")
_INTERFACE = re.compile(r"^(?:am|lga|usb|ddr|sata|pcie|wifi|cat|hdmi|rpm|atx|ip)\d")
_ROLE = {
    "cooler": r"\b(?:cpu coolers?|processor coolers?|heatsinks?)\b",
    "processor": r"\b(?:processors?|cpus?|ryzen|intel core)\b",
    "drive": r"\b(?:hard (?:drives?|disks?)|ssd|hdd|solid state drive)\b",
    "mouse": r"\b(?:mouse|mice)\b",
    "speaker": r"\bspeakers?\b",
    "cable": r"\b(?:cable|lead|cord)s?\b",
}


def norm(text: str) -> str:
    return " ".join(
        unicodedata.normalize("NFKC", text).casefold().replace("–", "-").replace("‑", "-").split()
    )


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", norm(text)))


def identifiers(text: str) -> set[str]:
    return {
        s
        for s in tokens(text)
        if len(s) >= 4
        and re.search("[a-z]", s)
        and re.search(r"\d", s)
        and not _INTERFACE.match(s)
        and not re.fullmatch(r"\d+(?:[gmt]b|mhz|ghz|cm|mm|w|hz|mah)", s)
    }


def literal(text: str, code: str) -> bool:
    parts = re.findall(r"[a-z]+|\d+", norm(code))
    pattern = r"[\s_-]*".join(parts)
    return bool(parts and re.search(r"(?<!\w)" + pattern + r"(?!\w)", norm(text)))


def capacities(text: str) -> set[int]:
    return {int(Decimal(v) * (1024 if u == "t" else 1)) for v, u in _CAP.findall(norm(text))}


def sockets(text: str) -> set[str]:
    return {re.sub(r"[ -]", "", v) for v in _SOCKET.findall(norm(text))}


def brand(title: str) -> str:
    name = norm(title)
    for multi in ("western digital", "cooler master", "hewlett packard", "fractal design"):
        if name.startswith(multi + " "):
            return multi
    match = re.match(r"([a-z][a-z0-9-]+)\b", name)
    return match[1] if match and match[1] not in {"new", "the", "original", "genuine"} else ""


def relation_for(task: str, proposed: str, has_reference: bool) -> str:
    text = norm(task)
    if not has_reference:
        return "direct"
    if re.search(r"\b(?:alternatives?|substitutes?|replacements?)\b", text):
        return "substitute"
    if re.search(r"\b(?:compatible with|compatibility|works? with|fits?)\b", text):
        return "compatible"
    if re.search(r"\b(?:same (?:product|item|model|variant)|identical|this exact)\b", text):
        return "same"
    return proposed


@dataclass(frozen=True)
class Requirements:
    relation: str
    role: str
    codes: tuple[str, ...]
    socket: tuple[str, ...]
    capacity_gb: int | None
    manufacturer: str
    required_terms: tuple[str, ...]
    unresolved: tuple[str, ...]
    other_store: bool

    def record(self) -> dict:
        return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items()}

    def routes(self) -> list[str]:
        queries = list(self.codes)
        if self.capacity_gb and self.manufacturer:
            n = self.capacity_gb
            size = f"{n // 1024}TB" if n % 1024 == 0 else f"{n}GB"
            queries.extend([f"{self.manufacturer} {size}", size, self.manufacturer])
        if self.manufacturer and self.role:
            queries.append(f"{self.manufacturer} {self.role}")
        return queries


def parse(task: str, proposed: str, titles: list[str]) -> Requirements:
    text = norm(task)
    relation = relation_for(text, proposed, bool(titles))
    subject = re.split(
        r"\b(?:compatible with|excluding|except|without|but not|instead of|"
        r"for my|for this|reference:|avoid)\b",
        text,
        maxsplit=1,
    )[0]
    role = next((k for k, v in _ROLE.items() if re.search(v, subject)), "")
    if relation == "same":
        role = ""
    if role == "cooler" and re.search(r"\b(?:cpu|processor) (?:with|w/) ", subject):
        role = "processor"
    codes = []
    if relation in ("direct", "compatible"):
        cpu = _CPU.search(subject)
        quoted = re.search(
            r'\b(?:sku|model(?: code| token)?|part number)\s*[:#]?\s*["\']?([a-z0-9][a-z0-9-]{2,})',
            subject,
        )
        if cpu and role == "processor":
            codes = [cpu[0]]
        elif quoted and re.search(r"\d", quoted[1]):
            codes = [quoted[1]]
        elif relation == "direct":
            codes = [
                s
                for s in _SKU.findall(subject)
                if not _INTERFACE.match(re.sub(r"[- ]", "", s)) and " " not in s
            ]
        if len(set(codes)) > 1 and not re.search(r"\b(?:each|either|or|both)\b", subject):
            codes = []
    missing = []
    source = titles[0] if len(titles) == 1 else ""
    socket = set()
    if relation == "compatible" and role == "processor" and "socket" in text:
        socket = sockets(source)
        if len(socket) != 1:
            missing.append("ambiguous reference socket")
    factor = re.search(
        r"\b(twice|double|half) (?:the |its )?(?:storage )?(?:capacity|storage)\b", text
    )
    target = None
    if factor and relation == "substitute":
        values = capacities(source)
        if len(values) == 1:
            n = next(iter(values))
            if factor[1] == "half" and n % 2:
                missing.append("fractional capacity")
            else:
                target = n // 2 if factor[1] == "half" else 2 * n
        else:
            missing.append("ambiguous reference capacity")
    maker = ""
    if relation in ("substitute", "compatible") and re.search(
        r"\bsame (?:brand|manufacturer)\b", text
    ):
        maker = brand(source)
        if not maker:
            missing.append("unknown reference brand")
    terms = re.findall(r'\b(?:term|phrase|word) ["“]([^"”]{1,45})["”]', text)
    return Requirements(
        relation,
        role,
        tuple(dict.fromkeys(codes)),
        tuple(sorted(socket)),
        target,
        maker,
        tuple(terms),
        tuple(missing),
        bool(re.search(r"\b(?:other|different|another) (?:shop|store|seller|vendor)s?\b", text)),
    )


def inspect_title(spec: Requirements, title: str, reference: str = "") -> dict:
    """Missing facts differ from contradictory evidence. Neither can prove eligibility."""
    yes: list[str] = []
    no: list[str] = []
    gaps = list(spec.unresolved)
    text = norm(title)
    if spec.codes:
        code = next((k for k in spec.codes if literal(text, k)), "")
        if code:
            yes.append("model " + code)
        else:
            gaps.append("requested model")
    if spec.role:
        if re.search(_ROLE[spec.role], text):
            yes.append("role " + spec.role)
        elif spec.relation != "same":
            gaps.append("purchase role")
        if spec.role == "processor" and re.search(
            r"\b(?:motherboard|cpu cooler|heatsink|laptop|desktop pc)\b", text
        ):
            no.append("host or accessory")
        if spec.role == "mouse" and re.search(r"\b(?:keyboard|mouse pad|mousepad)\b", text):
            no.append("bundle or accessory")
    if spec.socket:
        observed = sockets(text)
        if not observed:
            gaps.append("socket")
        elif not observed.intersection(spec.socket):
            no.append("socket mismatch")
        else:
            yes.append("socket " + spec.socket[0])
    if spec.capacity_gb is not None:
        values = capacities(text)
        if not values or len(values) > 1:
            gaps.append("single capacity")
        elif spec.capacity_gb not in values:
            no.append("capacity mismatch")
        else:
            yes.append(f"capacity {spec.capacity_gb}GB")
    for word in (spec.manufacturer, *spec.required_terms):
        if word:
            if re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text):
                yes.append("literal " + word)
            else:
                gaps.append("required title term " + word)
    overlap = []
    if spec.relation == "same":
        if not reference:
            gaps.append("reference")
        common = identifiers(reference) & identifiers(title)
        overlap = sorted(tokens(reference) & tokens(title))
        if common:
            yes.append("shared identifier " + ",".join(sorted(common)))
        sizes = set(re.findall(r"\d+\.\d+", norm(reference))) & set(re.findall(r"\d+\.\d+", text))
        if (
            not common
            and len([k for k in overlap if len(k) > 2]) + int(len(sizes) >= 2) < 2
            and norm(reference) != text
        ):
            gaps.append("insufficient identity evidence")
        if (
            capacities(reference)
            and capacities(title)
            and not capacities(reference) & capacities(title)
        ):
            no.append("variant capacity")
    return dict(
        support=yes, conflicts=no, missing=gaps, overlap=overlap, admissible=not (no or gaps)
    )
