from __future__ import annotations

import re
from datetime import date
from typing import Literal

from piphi_runtime_kit_python import RuntimeConfig
from pydantic import BaseModel, Field, model_validator

ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
STREAM_ID = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?")


def parse_iso_date(value: str, field: str) -> date:
    if not ISO_DATE.fullmatch(value):
        raise ValueError(f"{field} must use YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be a real calendar date") from exc


class Recurrence(BaseModel):
    frequency: Literal["weekly", "monthly"]
    interval: int = Field(default=1, ge=1, le=52)
    start_date: str
    end_date: str | None = None

    @model_validator(mode="after")
    def validate_dates(self) -> Recurrence:
        start = self.parsed_start_date()
        end = self.parsed_end_date()
        if end is not None and end < start:
            raise ValueError("recurrence end_date cannot precede start_date")
        if self.frequency == "monthly" and self.interval > 24:
            raise ValueError("monthly recurrence interval cannot exceed 24")
        return self

    def parsed_start_date(self) -> date:
        return parse_iso_date(self.start_date, "recurrence start_date")

    def parsed_end_date(self) -> date | None:
        return parse_iso_date(self.end_date, "recurrence end_date") if self.end_date else None


class ScheduleException(BaseModel):
    date: str
    action: Literal["skip", "reschedule"]
    replacement_date: str | None = None

    @model_validator(mode="after")
    def validate_action(self) -> ScheduleException:
        self.parsed_date()
        replacement = self.parsed_replacement_date()
        if self.action == "reschedule" and replacement is None:
            raise ValueError("reschedule exceptions require replacement_date")
        if self.action == "skip" and replacement is not None:
            raise ValueError("skip exceptions cannot include replacement_date")
        return self

    def parsed_date(self) -> date:
        return parse_iso_date(self.date, "exception date")

    def parsed_replacement_date(self) -> date | None:
        return parse_iso_date(self.replacement_date, "replacement_date") if self.replacement_date else None


class ScheduleStream(BaseModel):
    id: str
    waste_type: str = Field(min_length=1, max_length=60)
    recurrence: Recurrence | None = None
    dates: list[str] = Field(default_factory=list, max_length=366)
    exceptions: list[ScheduleException] = Field(default_factory=list, max_length=366)

    @model_validator(mode="after")
    def validate_stream(self) -> ScheduleStream:
        if not STREAM_ID.fullmatch(self.id):
            raise ValueError("stream id must be a stable lowercase slug")
        self.waste_type = self.waste_type.strip()
        parsed = self.parsed_dates()
        if len(parsed) != len(self.dates):
            raise ValueError("explicit dates must not contain duplicates")
        exception_dates = [item.date for item in self.exceptions]
        if len(exception_dates) != len(set(exception_dates)):
            raise ValueError("a date can have only one exception")
        if self.recurrence is None and not parsed:
            raise ValueError("a stream requires recurrence or at least one explicit date")
        return self

    def parsed_dates(self) -> set[date]:
        return {parse_iso_date(value, "explicit date") for value in self.dates}


class DeviceConfig(RuntimeConfig):
    host: str = "manual-schedule"
    alias: str | None = Field(default=None, max_length=80)
    schedule_timezone: str = "UTC"
    streams: list[ScheduleStream] = Field(default_factory=list, min_length=1, max_length=32)

    @model_validator(mode="after")
    def validate_stream_ids(self) -> DeviceConfig:
        ids = [stream.id for stream in self.streams]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate stream ids are not allowed")
        # Import lazily to keep schema construction free of a zoneinfo cycle.
        from .manual_schedule import validate_timezone

        validate_timezone(self.schedule_timezone)
        return self
