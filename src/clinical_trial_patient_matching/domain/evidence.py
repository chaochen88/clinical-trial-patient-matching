"""Validated evidence-lookup result used by durable review workers."""

from typing import Literal

from pydantic import Field

from clinical_trial_patient_matching.domain.base import StrictModel


class ToolResult(StrictModel):
    status: Literal["ok", "not_found", "truncated", "error"]
    rows: list[dict] = Field(default_factory=list)
    source_version: str
    coverage: dict
    error: str | None = None
