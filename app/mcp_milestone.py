"""Validated inputs for TriggerToDo milestone MCP writes."""

from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictStr, StringConstraints, model_validator


MilestoneId = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
MilestoneTitle = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=512)]
MilestoneRef = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=128)]


def _validate_scrum_ref(value: str) -> str:
    if int(value) > 2**63 - 1:
        raise ValueError("Sprint ID must be at most 9223372036854775807")
    return value


MilestoneScrumRef = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, pattern=r"^[1-9][0-9]*$", max_length=19),
    AfterValidator(_validate_scrum_ref),
]


def _validate_milestone_at(value: str) -> str:
    datetime.fromisoformat(value)
    return value


MilestoneAt = Annotated[
    str,
    StringConstraints(
        strict=True,
        strip_whitespace=True,
        pattern=(
            r"^[0-9]{4}-[0-9]{2}-[0-9]{2}"
            r"(?:T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
            r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?)?$"
        ),
    ),
    AfterValidator(_validate_milestone_at),
    Field(description="ISO date or date-time, e.g. 2026-12-20 or 2026-12-20T09:00; preserves the supplied local time or offset"),
]


class MilestoneChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: MilestoneTitle | None = None
    milestone_at: MilestoneAt | None = Field(default=None, description="Pass null to clear the milestone time")
    location: StrictStr | None = Field(default=None, description="Pass null to clear the location")
    notes: StrictStr | None = Field(default=None, description="Pass null to clear the notes")
    epic_keys: list[MilestoneRef] | None = Field(default=None, description="Replace Epic links; [] or null clears them")
    task_ids: list[MilestoneRef] | None = Field(default=None, description="Replace task links; [] or null clears them")
    scrum_ids: list[MilestoneScrumRef] | None = Field(default=None, description="Replace Sprint links using string IDs; [] or null clears them")

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set:
            raise ValueError("Specify at least one milestone field to update")
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("title cannot be null")
        return self
