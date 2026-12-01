"""Strict, read-only browser action contract."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

BrowserActionType = Literal[
    "navigate",
    "observe",
    "read_text",
    "select_option",
    "screenshot",
]


class BrowserAction(BaseModel):
    """A shaped action; the session independently enforces its read-only policy."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    type: BrowserActionType
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    selector: str | None = Field(default=None, min_length=1, max_length=500)
    value: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_shape(self) -> Self:
        self.validate_shape()
        return self

    def validate_shape(self) -> None:
        """Retained for callers that explicitly validate existing actions."""
        if self.type == "navigate":
            if not self.url:
                raise ValueError("navigate requires url")
            if self.selector is not None or self.value is not None:
                raise ValueError("navigate does not accept selector or value")
            return
        if self.url is not None:
            raise ValueError(f"{self.type} does not accept url")
        if self.type in {"read_text", "select_option"} and not self.selector:
            raise ValueError(f"{self.type} requires selector")
        if self.type == "select_option":
            if self.value is None:
                raise ValueError("select_option requires value")
            return
        if self.value is not None:
            raise ValueError(f"{self.type} does not accept value")
        if self.type != "read_text" and self.selector is not None:
            raise ValueError(f"{self.type} does not accept selector")
