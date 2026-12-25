"""Optional product vs accessory screen evaluated *after* the four primary arms froze.

This is a precision-oriented English heuristic. Only visited offers already proposed
by the policy may pass. It cannot add a new URL or change any price comparison.
"""

from __future__ import annotations

import re
import unicodedata

from evals.miniwob import research31

# Product-neutral head nouns. A standalone accessory can itself be the goal.
_ACCESSORY = re.compile(
    r"\b(?:watch\s*bands?|wrist\s*bands?|bands?|straps?|bracelets?|lanyards?|"
    r"cases?|sleeves?|covers?|shells?|protectors?|skins?|pouches?|bags?|backpacks?|"
    r"stands?|mounts?|holders?|brackets?|racks?|hangers?|clamps?|cradles?|"
    r"docks?|docking stations?|chargers?|charging (?:pads?|stations?|bases?)|"
    r"power (?:supplies|supply|adapters?)|batter(?:y|ies)|adapters?|adaptors?|"
    r"cables?|cords?|filters?|cartridges?|toners?|replacement parts?|"
    r"ear\s*pads?|cushions?|caps?|keycaps?|lens hoods?|remote controls?|"
    r"spare parts?|accessor(?:y|ies)|screen guards?|cleaning kits?|"
    r"stylus|styli|refills?|decals?|replacement|spare)\b"
)
_BUNDLE = re.compile(
    r"\b(?:bundled? with|supplied with|including|includes?|included with|"
    r"comes? with|with|w/|plus|and a|complete with|together with)\b|\s\+\s"
)
_FITS = re.compile(
    r"\b(?:compatible with|compatible w/|designed for|for use with|fits?|"
    r"made for|for|suitable for|works with|intended for)\s+"
)
# "Metal case" can describe the enclosure of a device. Do not hide a device
# just because an enclosure material appears in its product specifications.
_HOUSING = re.compile(
    r"\b(?:aluminium|aluminum|titanium|steel|ceramic|alloy|resin) (?:body|case)\b"
)
_DEVICE = re.compile(
    r"\b(?:smart\s*watch|phones?|smartphones?|laptops?|notebooks?|cameras?|"
    r"tablets?|printers?|headphones?|earbuds?|monitors?|drones?|speakers?|"
    r"consoles?|readers?|vacuum|computers?|televisions?|projectors?|desktop|"
    r"gps|gpus?|routers?|recorders?|bikes?)\b"
)


def normalize(s):
    raw = unicodedata.normalize("NFKC", s).casefold()
    return " ".join(re.sub(r"[-_–—]+", " ", raw).split())


def role(text: str, *, request=False) -> str:
    """Read the product phrase before the compatibility target or bundled extras."""
    value = normalize(text)
    if request:
        value = re.sub(
            r"^.*?\b(?:offers?|deals?|prices?|listings?|looking|searching|shopping) for\s+",
            "",
            value,
            count=1,
        )
        value = re.split(r"[.?!;]|\b(?:not|except|excluding|without|but no)\b", value, maxsplit=1)[
            0
        ]
    value = _HOUSING.sub("housing", value)
    value = re.sub(r"\b(?:with|includes?) (?:a )?(?:built in|integrated)\b", "with ", value)
    # "Compatible with" relates an accessory to a device, unlike "with a pouch".
    value = re.sub(r"\b(?:compatible|works|for use) with\b", "for", value)
    main = _FITS.split(value, 1)[0]
    head = _BUNDLE.split(main, 1)[0]
    if _ACCESSORY.search(head):
        # An integrated power source, not a battery sold on its own.
        if re.search(r"\b(?:battery life|battery powered|hours? battery|battery capacity)\b", head):
            head = re.sub(r"\bbattery\b", "", head)
        if _ACCESSORY.search(head):
            return "accessory"
    if _DEVICE.search(head) or request:
        return "product"
    return "unknown"


def screen(task: str, offers: list[dict], proposed: list[str]) -> tuple[list[str], dict]:
    """Return a subset in the same order, with reasons for explicitly conflicting roles."""
    by_url = {offer["url"]: offer["title"] for offer in offers}
    if len(set(proposed)) != len(proposed) or not set(proposed) <= by_url.keys():
        raise ValueError("expected unique visited links")
    target = role(research31.brief(task), request=True)
    kept = []
    dropped = {}
    for url in proposed:
        actual = role(by_url[url])
        if actual != "unknown" and actual != target:
            dropped[url] = actual
        else:
            kept.append(url)
    return kept, dict(target=target, dropped=dropped)
