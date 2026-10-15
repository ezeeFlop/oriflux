"""The typed query object — the single query contract (PRD §8.3).

Validation against the registry happens here, at schema level: a request
naming an unknown metric or dimension never reaches SQL building, and the
error message lists what IS available (Ask Oriflux and MCP clients repair
themselves from these messages).
"""

from datetime import timedelta
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from oriflux.query.registry import ARCHIVE_METRICS, DIMENSIONS, METRICS

_HOUR_GRANULARITY_MAX = timedelta(days=31)


class Period(BaseModel):
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("period end must be after start")
        if self.end - self.start > timedelta(days=1830):
            raise ValueError("queries are limited to five years")
        return self


class Filter(BaseModel):
    dimension: str
    op: Literal["eq", "neq", "in", "prefix"]
    value: str | list[str]

    @field_validator("dimension")
    @classmethod
    def _known_dimension(cls, value: str) -> str:
        if value not in DIMENSIONS:
            raise ValueError(
                f"unknown dimension: {value!r} — available: {', '.join(sorted(DIMENSIONS))}"
            )
        return value

    @model_validator(mode="after")
    def _prefix_takes_a_single_string(self) -> "Filter":
        if isinstance(self.value, list) and len(self.value) > 100:
            raise ValueError("filters accept at most 100 values")
        if any(
            len(v) > 4096 for v in (self.value if isinstance(self.value, list) else [self.value])
        ):
            raise ValueError("filter value exceeds 4096 characters")
        if self.op != "in" and not isinstance(self.value, str):
            raise ValueError("eq, neq and prefix filters take a single string value")
        if self.op == "in" and not isinstance(self.value, list):
            raise ValueError("in filters take a list of values")
        return self


class QueryRequest(BaseModel):
    metric: str
    resolution: Literal["raw", "daily"] = "raw"
    dimensions: list[str] = Field(default_factory=list, max_length=5)
    filters: list[Filter] = Field(default_factory=list, max_length=20)
    granularity: Literal["hour", "day", "week", "month"] | None = None
    period: Period
    compare_to: Literal["previous_period", "previous_year"] | None = None

    @model_validator(mode="after")
    def _resolution(self) -> Self:
        if self.resolution == "raw":
            if self.period.end - self.period.start > timedelta(days=397):
                raise ValueError("raw queries are limited to 397 days; use daily archives")
            return self
        if self.metric not in ARCHIVE_METRICS:
            raise ValueError("daily archives support: " + ", ".join(sorted(ARCHIVE_METRICS)))
        if self.granularity == "hour" or any(
            d not in {"project_id", "currency"}
            for d in [*self.dimensions, *(f.dimension for f in self.filters)]
        ):
            raise ValueError("daily archives support project/currency and day/week/month buckets")
        if any(
            bound.hour
            or bound.minute
            or bound.second
            or bound.microsecond
            or bound.utcoffset() != timedelta(0)
            for bound in (self.period.start, self.period.end)
        ):
            raise ValueError("daily archive boundaries must be midnight UTC")
        return self

    @field_validator("metric")
    @classmethod
    def _known_metric(cls, value: str) -> str:
        if value not in METRICS:
            raise ValueError(f"unknown metric: {value!r} — available: {', '.join(sorted(METRICS))}")
        return value

    @field_validator("dimensions")
    @classmethod
    def _known_dimensions(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("dimensions must be unique")
        for name in value:
            if name not in DIMENSIONS:
                raise ValueError(
                    f"unknown dimension: {name!r} — available: {', '.join(sorted(DIMENSIONS))}"
                )
        return value

    @model_validator(mode="after")
    def _dimensions_must_match_the_metric_source(self) -> Self:
        if (
            self.metric in {"revenue", "mrr", "mrr_change"}
            and "currency" not in self.dimensions
            and not any(f.dimension == "currency" and f.op == "eq" for f in self.filters)
        ):
            raise ValueError("money metrics require a currency dimension or one currency filter")
        if self.metric in {"mrr", "mrr_change"} and (
            self.granularity
            or any(d not in {"currency", "project_id"} for d in self.dimensions)
            or any(f.dimension not in {"currency", "project_id"} for f in self.filters)
        ):
            raise ValueError(
                "MRR supports project and currency breakdowns without time granularity"
            )
        source = METRICS[self.metric].source
        compatible = sorted(n for n, d in DIMENSIONS.items() if source in d.sources)
        for name in [*self.dimensions, *(f.dimension for f in self.filters)]:
            if source not in DIMENSIONS[name].sources:
                raise ValueError(
                    f"dimension {name!r} is not available for metric {self.metric!r} — "
                    f"available: {', '.join(compatible)}"
                )
        return self

    @model_validator(mode="after")
    def _hour_granularity_needs_a_short_period(self) -> Self:
        if (
            self.granularity == "hour"
            and self.period.end - self.period.start > _HOUR_GRANULARITY_MAX
        ):
            raise ValueError(
                "granularity 'hour' is limited to periods of 31 days or less — "
                "use 'day', 'week' or 'month' for longer ranges"
            )
        return self
