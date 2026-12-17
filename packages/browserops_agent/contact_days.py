"""Normalize explicit lower bounds for integer days since last contact."""

from __future__ import annotations

import re
from typing import Literal

DIGITS = "零一二三四五六七八九"
NUMBER = r"(?:[0-9]+|[零〇一二两三四五六七八九十百]+)"
_PERIOD = rf"({NUMBER})个?整?(天|日|周|星期)"


def number(text: str) -> int:
    """Parse ordinary quantities up to hundreds, rejecting ambiguous abbreviations."""
    text = text.replace("两", "二").replace("〇", "零")
    if text.isascii() and text.isdecimal() and len(text) <= 4:
        return int(text)
    digit = f"[{DIGITS[1:]}]"
    match = re.fullmatch(rf"({digit})百(零{digit}|{digit}十{digit}?)?", text)
    if match:
        rest = number(match[2].removeprefix("零")) if match[2] else 0
        return 100 * DIGITS.index(match[1]) + rest
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", text):
        tens, units = text.split("十")
        return 10 * DIGITS.index(tens or "一") + DIGITS.index(units or "零")
    if len(text) == 1 and text in DIGITS:
        return DIGITS.index(text)
    raise ValueError("unsupported quantity")


def contact_bound(
    text: str,
) -> int | Literal["unlimited", "unsupported"] | None:
    """Return None when the wording alone does not establish one explicit bound."""
    text = re.sub(r"\s+", "", text)
    if "联系" not in text or re.search(r"工单(?:已|积压|创建|逾期|等待|超过)", text):
        return None
    if re.search(rf"(不超过|至多|未超过|(?<!不)少于|小于|不多于|恰好|等于){_PERIOD}", text):
        return "unsupported"
    if re.search(rf"{_PERIOD}(?:以内|之内|以下)", text):
        return "unsupported"
    limits = set()
    for match in re.finditer(rf"(超过|大于|至少|不少于|已满|(?<!刚)满){_PERIOD}", text):
        try:
            n = number(match[2])
        except ValueError:
            return "unsupported"
        days = n * (7 if match[3] in ("周", "星期") else 1)
        limits.add(days + int(match[1] in ("超过", "大于")))
    # Inclusive suffixes must qualify the contact interval, not a ticket age.
    for match in re.finditer(
        rf"(?<![0-9.负-]){_PERIOD}(?:或更久|及以上|或以上)(?:没有|没|未)联系", text
    ):
        try:
            limits.add(number(match[1]) * (7 if match[2] in ("周", "星期") else 1))
        except ValueError:
            return "unsupported"
    if len(limits) > 1:
        return "unsupported"
    if limits:
        result = limits.pop()
        return result if 0 <= result <= 365 else "unsupported"
    if re.search(r"不限(?:制)?(?:上次)?联系时间|不用管什么时候联系|联系时间不限", text):
        return "unlimited"
    return None
