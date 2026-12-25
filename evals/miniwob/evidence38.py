"""Enforce title-only evidence upstream of either policy and check explicit model IDs."""

from __future__ import annotations

import re
import unicodedata

from evals.miniwob import routes35


class TitleView:
    """Pass navigation handles, shop facts, and visible price/title, never descriptions."""

    def __init__(self, browser):
        self.browser = browser

    @property
    def used(self):
        return self.browser.used

    @property
    def has_next(self):
        return self.browser.has_next

    @staticmethod
    def project(item):
        return {k: item[k] for k in ("title", "price", "url")}

    def search(self, store, query):
        return [self.project(c) for c in self.browser.search(store, query)]

    def next_page(self, store):
        return [self.project(c) for c in self.browser.next_page(store)]

    def inspect(self, store, slot):
        return self.project(self.browser.inspect(store, slot))

    def reference(self, url):
        return self.project(self.browser.reference(url))

    def submit(self, urls):
        return self.browser.submit(urls)


def compact(s):
    return re.sub("[^a-z0-9]", "", unicodedata.normalize("NFKC", s).casefold())


def required_code(task):
    """Only a unique explicit SKU in the purchase subject, never a port or host."""
    subject = re.split(
        r"\b(?:compatible|except|excluding|not|avoid|without|for (?:my|the device|this)|"
        r"to connect|such as|instead of|similar to|alternative to|like|works? with)\b",
        task,
        maxsplit=1,
        flags=re.I,
    )[0]
    if re.search(r"\b(?:either|or|variants?|alternatives?|substitutes?)\b", subject, re.I):
        return ""
    candidates = {}
    for word in routes35._tokens(subject):
        norm = compact(word)
        if (
            len(norm) < 5
            or not routes35._code([word])
            or len(re.findall("[0-9]", norm)) < 2
            or not re.search("[a-z]{2}", norm)
            or re.match(r"^\d", norm)
            or re.match(
                r"^(?:usb|ddr|sata|pcie?|wifi|bt|hdmi|displayport|lga|socket|atx|lpddr|sodimm)\d",
                norm,
            )
        ):
            continue
        candidates.setdefault(word.casefold(), word)
    return next(iter(candidates.values())) if len(candidates) == 1 else ""


def mentions(title, code):
    parts = re.findall("[a-z]+|[0-9]+", unicodedata.normalize("NFKC", code).casefold())
    if not parts:
        return False
    joined = r"[\W_]*".join(parts)
    return bool(
        re.search(
            r"(?<![a-z0-9])" + joined + r"(?![a-z0-9])",
            unicodedata.normalize("NFKC", title).casefold(),
        )
    )


def bind(task, relation, item, assessment):
    code = required_code(task) if relation == "direct" else ""
    if not code:
        return assessment
    if not mentions(item["title"], code):
        return dict(
            assessment,
            status="conflict",
            conflicts=assessment["conflicts"] + ["requested model not evidenced in title"],
        )
    return dict(assessment, support=assessment["support"] + ["literal model " + code])
