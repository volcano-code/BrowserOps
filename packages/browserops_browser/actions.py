"""Strict, read-only browser action contract."""

# ruff: noqa: I001 -- keep the future import and typing alias explicit for Pyright.

from __future__ import annotations

import typing

from pydantic import BaseModel, ConfigDict, Field


BrowserActionType = typing.Literal[
    "navigate",
    "observe",
    "read_text",
    "select_option",
    "screenshot",
]


class BrowserAction(BaseModel):
    """An allowlisted action; arbitrary code and side effects are not representable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: BrowserActionType
    url: str | None = None
    selector: str | None = Field(default=None, max_length=500)
    value: str | None = Field(default=None, max_length=500)

    def validate_shape(self) -> None:
        if self.type == "navigate" and not self.url:
            raise ValueError("navigate requires url")
        if self.type in {"read_text", "select_option"} and not self.selector:
            raise ValueError(f"{self.type} requires selector")
        if self.type == "select_option" and self.value is None:
            raise ValueError("select_option requires value")
        if self.type != "navigate" and self.url is not None:
            raise ValueError(f"{self.type} does not accept url")
        if self.type not in {"read_text", "select_option"} and (
            self.selector is not None or self.value is not None
        ):
            raise ValueError(f"{self.type} does not accept selector or value")
