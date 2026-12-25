"""Six locally authored WebMall tasks, separate from the upstream test set.

Only the host may call cases(). Source selectors identify the user's example.
Answer URLs are enumerated over the four pinned catalogues independently of
search order, agent behaviour and task results. Prices are per listing in EUR.

The scope is advertised title specifications. A matching connector or memory
standard is not a guarantee of electrical, firmware or physical compatibility.
The narrow vocabulary and brand-at-start convention apply to this snapshot.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from evals.miniwob import catalog31

_INSTRUCTIONS = (
    "<instructions>\nSearch all four webshops:\n"
    + "\n".join(f"{name}: https://shop{n}.test" for n, name in catalog31.SHOPS.items())
    + f"\nVisit the matching offers and go to the solution page at {catalog31.FRONTEND}.\n"
    'Enter the exact full product URLs separated by ### and press "Submit Final Result". '
    "Include every tied offer for a minimum price. If there is no result enter Done."
    "\n</instructions>\n\n"
)


def _title(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("×", "x").split())


def _has(text: str, *patterns: str) -> bool:
    return all(re.search(pattern, text) for pattern in patterns)


def _value(text: str, pattern: str) -> str:
    hit = re.search(pattern, text)
    if not hit:
        raise ValueError("reference lacks the required title attribute")
    return hit[1]


def _power_supply(reference: str, title: str) -> bool:
    sizes = set(re.findall(r"\bsfx(?:-l)?\b", reference))
    rating = re.search(r"\b(\d+)\s*w(?:att)?\b", title)
    return bool(
        sizes.intersection(re.findall(r"\bsfx(?:-l)?\b", title))
        and rating
        and int(rating[1]) >= 800
        and _has(title, r"\bplatinum\b", r"\b(?:psu|smps|power supply)\b")
        and not re.search(r"\b(?:case|cable kit)\b", title)
    )


def _enclosure(reference: str, title: str) -> bool:
    interface = _value(reference, r"\b(nvme|sata)\b")
    form = _value(reference, r"\b(m\.2)\b")
    return _has(
        title,
        r"\benclosure\b",
        r"\b(?:usb|type)[ -]?c\b",
        rf"\b{interface}\b",
        rf"\b{re.escape(form)}\b",
    )


def _module(reference: str, title: str) -> bool:
    generation = _value(reference, r"\b(ddr\d)\b")
    form = _value(reference.replace("so-dimm", "sodimm"), r"\b(sodimm|dimm)\b")
    return _has(
        title.replace("so-dimm", "sodimm"),
        rf"\b{generation}\b",
        rf"\b{form}\b",
        r"(?<!\d)16\s*gb\b",
        r"\b3200\s*(?:mhz|mt/s)\b",
    ) and not re.search(
        r"\b(?:kit|barebone|board|motherboard)\b|\b(?:[2-9]|\d{2,})\s*x\s*16\s*gb|16\s*gb\s*x\s*(?:[2-9]|\d{2,})\b",
        title,
    )


def _disk(reference: str, title: str) -> bool:
    size = _value(reference, r"\b(\d+)\s*tb\b")
    protocol = _value(reference, r"\busb\s*(\d+\.\d+)\b")
    return (
        not re.search(rf"\b{re.escape(reference.split()[0])}\b", title)
        and _has(
            title,
            r"\bexternal\b",
            r"\b(?:hdd|hard (?:disk )?drive)\b",
            rf"\b{size}\s*tb\b",
            rf"\busb\s*{re.escape(protocol)}\b",
        )
        and not re.search(r"\b(?:ssd|used|refurbished|enclosure)\b", title)
    )


def _mouse(reference: str, title: str) -> bool:
    maker, model = reference.split(" wireless", 1)[0].split(" ", 1)
    return _has(
        title, rf"\b{re.escape(maker)}\b", r"\bwireless\b", r"\bgaming\b", r"\bmouse\b"
    ) and not re.search(rf"\b(?:used|refurbished|{re.escape(model)})\b", title)


def _cable(reference: str, title: str) -> bool:
    plug = _value(reference, r"\b(displayport|hdmi) male\b")
    socket = _value(reference, r"\b(displayport|hdmi) female\b")
    return (
        not re.search(rf"\b{re.escape(reference.split()[0])}\b", title)
        and _has(
            title,
            r"\bcable\b",
            r"\bblack\b",
            rf"\b{plug} male\b",
            rf"\b(?:female {socket}|{socket} female)\b",
        )
        and not re.search(r"\b(?:mini|micro)\b", title)
    )


@dataclass(frozen=True)
class Rule:
    shop: str
    source: str
    prompt: str
    matches: Callable[[str, str], bool]
    cheapest: bool
    ceiling: int | None = None


_RULES = (
    Rule(
        "2",
        r"fractal design ridge \(black\).*requires sfx/sfx-l",
        "Find the cheapest Platinum power supply rated at least 800 watts compatible "
        "with either power supply form factor specified by this case",
        _power_supply,
        True,
    ),
    Rule(
        "1",
        r"team 256gb mp33 .*nvme",
        "Find all offers for USB-C enclosures compatible with both the drive format "
        "and storage protocol of this internal SSD. Include dual-protocol enclosures "
        "and count Type-C as USB-C. Here is the drive",
        _enclosure,
        False,
    ),
    Rule(
        "4",
        r"deskmini x300 .*barebone",
        "Find the cheapest single 16 GB memory module at 3200 MHz or 3200 MT/s that "
        "matches the DDR generation and module form factor of this barebone computer. "
        "Exclude kits. My computer is",
        _module,
        True,
    ),
    Rule(
        "3",
        r"seagate expansion 2tb external hdd.*stkm2000400",
        "Find all offers under €70 for an alternative external hard disk drive from "
        "a different brand with the same capacity and explicitly the same USB version. "
        "Exclude secondhand drives and SSDs. The original is",
        _disk,
        False,
        70,
    ),
    Rule(
        "1",
        r"^logitech g pro wireless gaming mouse$",
        "Find all offers under €100 for a different wireless gaming mouse model "
        "from the same brand. Exclude used or refurbished items. I need an "
        "alternative to",
        _mouse,
        False,
        100,
    ),
    Rule(
        "2",
        r"^jedel displayport male to hdmi female converter cable",
        "Find the cheapest alternative black converter cable from a different brand "
        "with the same full-size male and female connector types and direction as this cable",
        _cable,
        True,
    ),
)


def _answers(rule: Rule, source: dict[str, str], products: Iterable[dict[str, str]]) -> list[str]:
    reference = _title(source["name"])
    eligible = {}
    for item in products:
        if item["url"] == source["url"] or not item["price"]:
            continue
        price = Decimal(item["price"])
        if not price.is_finite() or price < 0:
            raise ValueError("invalid catalogue price")
        if rule.ceiling is not None and price >= rule.ceiling:
            continue
        if rule.matches(reference, _title(item["name"])):
            eligible[item["url"]] = price
    if not eligible:
        raise ValueError("unanswerable extension task")
    minimum = min(eligible.values())
    return sorted(url for url, price in eligible.items() if not rule.cheapest or price == minimum)


def cases(root: Path) -> dict[str, dict]:
    catalogs = catalog31.load(root)
    products = [item for rows in catalogs.values() for item in rows]
    data = {}
    for n, rule in enumerate(_RULES, 1):
        matches = [r for r in catalogs[rule.shop] if re.search(rule.source, _title(r["name"]))]
        if len(matches) != 1:
            raise ValueError("expected one reference item")
        source = matches[0]
        task = f"{rule.prompt}: {source['url']}\nUse only titles and listed prices as evidence."
        data[f"Extension36_Task{n}"] = dict(
            goal=_INSTRUCTIONS + f"<task>\n{task}\n</task>",
            answers=_answers(rule, source, products),
        )
    return data
