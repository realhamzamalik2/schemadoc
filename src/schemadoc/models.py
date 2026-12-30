"""Shared data shapes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Severity = Literal["error", "warning", "info"]
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


class Issue(BaseModel):
    code: str
    severity: Severity
    message: str
    where: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)


class Block(BaseModel):
    """One structured-data block, normalised to a JSON-LD like shape."""

    syntax: Literal["json-ld", "microdata", "rdfa"]
    index: int
    entities: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None
    line: int | None = None

    @property
    def label(self) -> str:
        return f"{self.syntax} block {self.index + 1}"


class FactRow(BaseModel):
    fact: str
    cells: dict[str, list[str]]
    agree: bool

    @property
    def sources(self) -> int:
        """Places that give a value. The same place before and after JavaScript counts once."""
        return len({name.removesuffix(" after JS") for name, v in self.cells.items() if v})


class Fix(BaseModel):
    snippet: dict[str, Any]
    template: dict[str, Any]
    needs_choice: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    before_errors: int
    after_errors: int
    verified: bool


class PageResult(BaseModel):
    url: str
    status: int = 200
    page_type: str = "other"
    type_reason: str = ""
    title: str = ""
    types: list[str] = Field(default_factory=list)
    blocks: list[Block] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    facts: list[FactRow] = Field(default_factory=list)
    fix: Fix | None = None
    rendered: bool = False
    error: str | None = None

    def count(self, severity: str) -> int:
        return sum(i.severity == severity for i in self.issues)


class TypeCoverage(BaseModel):
    type: str
    pages: int
    checked: int
    at_least: float  # one-sided 95% lower bound for the share in the whole group

    @property
    def share(self) -> float:
        return self.pages / self.checked if self.checked else 0.0


class GroupIssue(BaseModel):
    code: str
    severity: Severity
    message: str
    pages: int
    examples: list[str]


class PageGroup(BaseModel):
    pattern: str
    page_type: str
    found: int
    found_is_estimate: bool = False
    found_low: int = 0  # likely range, only set when `found` is an estimate
    found_high: int = 0
    checked: int
    coverage: list[TypeCoverage] = Field(default_factory=list)
    missing_types: list[str] = Field(default_factory=list)
    issues: list[GroupIssue] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)


class SiteResult(BaseModel):
    site: str
    source: str
    urls_found: int
    pages_checked: int
    pages_failed: int = 0
    rendered_pages: int = 0
    seconds: float = 0
    groups: list[PageGroup] = Field(default_factory=list)
    site_issues: list[Issue] = Field(default_factory=list)
    pages: list[PageResult] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
