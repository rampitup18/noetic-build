"""Canonical, city-neutral schema.

Every city adapter converts its data into these models; every export reads
from them. Nothing here may depend on one city's format.

2.1: shared building blocks — IDs, source links, fixed value lists, and the
cleaned value types (text, dates) every model uses.
2.2: Project, ReviewCycle, and coordinate conversion.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Self

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field,
                      model_validator)

# ------------------------------------------------------------------- IDs

_CITY = re.compile(r"^[a-z][a-z0-9_]*$")


def make_id(city: str, native_id: str) -> str:
    """City-prefixed ID, e.g. make_id("san_antonio", "COM-PRJ-APP26-39800001")."""
    if not _CITY.match(city):
        raise ValueError(f"city must be lower_snake_case: {city!r}")
    native_id = native_id.strip()
    if not native_id:
        raise ValueError("native_id is empty")
    return f"{city}:{native_id}"


def _check_id(v: str) -> str:
    city, sep, native = v.partition(":")
    if not sep or not _CITY.match(city) or not native.strip():
        raise ValueError(f"not a city-prefixed id: {v!r}")
    return v


RecordId = Annotated[str, AfterValidator(_check_id)]

# ---------------------------------------------------------- cleaned values

_NULLS = {"", "null", "none", "n/a", "na"}


def _clean_text(v: object) -> object:
    if isinstance(v, str):
        v = v.strip()
        return None if v.lower() in _NULLS else v
    return v


def _clean_date(v: object) -> object:
    v = _clean_text(v)
    if not isinstance(v, str):
        return v  # None, or already a date
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"unrecognized date: {v!r}")


Text = Annotated[str | None, BeforeValidator(_clean_text)]
Day = Annotated[date | None, BeforeValidator(_clean_date)]
Num = Annotated[float | None, BeforeValidator(_clean_text)]
Longitude = Annotated[float | None, BeforeValidator(_clean_text), Field(ge=-180, le=180)]
Latitude = Annotated[float | None, BeforeValidator(_clean_text), Field(ge=-90, le=90)]


@lru_cache
def _transformer(epsg: int):
    from pyproj import Transformer

    return Transformer.from_crs(epsg, 4326, always_xy=True)


def to_lonlat(x: float, y: float, epsg: int) -> tuple[float, float]:
    """Projected coordinates -> (longitude, latitude) in WGS84.
    San Antonio state plane is EPSG:2278 (NAD83 Texas South Central, US feet)."""
    lon, lat = _transformer(epsg).transform(x, y)
    return round(lon, 6), round(lat, 6)

# ------------------------------------------------------------ source links

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SourceRef(BaseModel):
    """Where a value came from: a raw-store file, plus where inside it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sha256: Sha256
    page: int | None = Field(default=None, ge=1)  # 1-based PDF page
    row: int | None = Field(default=None, ge=1)   # 1-based CSV data row


class Record(BaseModel):
    """Base for every canonical record: unknown fields rejected, sources required."""

    model_config = ConfigDict(extra="forbid")

    sources: list[SourceRef] = Field(min_length=1)

# ------------------------------------------------------- fixed value lists


class FindingKind(StrEnum):
    ISSUE = "issue"          # must be resolved; the only kind used as an eval label
    CONDITION = "condition"  # printed on approved plans for inspectors; not an error
    NOTE = "note"            # informational


class FindingStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"    # applicant responded; NOT the same as cleared
    CLEARED = "cleared"      # reviewer accepted the resolution
    UNKNOWN = "unknown"


class ReviewOutcome(StrEnum):
    IN_REVIEW = "in_review"
    CHANGES_REQUIRED = "changes_required"  # SA "Additional Information Required"; Austin comments issued
    APPROVED = "approved"
    UNKNOWN = "unknown"

# ----------------------------------------------------------------- models


class Project(Record):
    """One case / permit application. Austin: one Site Plan Case row.
    San Antonio: one Accela record (e.g. Commercial Project Application)."""

    id: RecordId
    city: str
    native_id: str
    record_type: Text = None      # SA "PERMIT TYPE"; Austin SUB_TYPE
    name: Text = None
    work_type: Text = None
    address: Text = None
    longitude: Longitude = None   # WGS84 only; convert projected coords with to_lonlat()
    latitude: Latitude = None
    submitted_date: Day = None
    issued_date: Day = None       # Austin APPROVAL_DATE; SA DATE ISSUED
    vested_date: Day = None       # decides which code version applies (TX LGC Ch. 245)
    native_status: Text = None    # city's own status label, kept verbatim; may be empty
    valuation: Num = None
    area_sf: Num = None
    parcel: Text = None
    zoning: Text = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.id != make_id(self.city, self.native_id):
            raise ValueError(f"id {self.id!r} does not match city + native_id")
        if (self.longitude is None) != (self.latitude is None):
            raise ValueError("longitude and latitude must both be set or both empty")
        if self.submitted_date and self.issued_date and self.issued_date < self.submitted_date:
            raise ValueError("issued_date is before submitted_date")
        return self


class ReviewCycle(Record):
    """One discipline's review of one submission.
    Austin: a discipline's section of MCR "Update N". San Antonio: a Review Package."""

    id: RecordId
    project_id: RecordId
    discipline: str               # city's own name, e.g. "Fire", "Zoning"
    cycle_number: int = Field(ge=0)  # 0 = first review (Austin "Update 0")
    reviewer: Text = None
    started_date: Day = None
    due_date: Day = None
    completed_date: Day = None
    outcome: ReviewOutcome = ReviewOutcome.UNKNOWN

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.started_date and self.completed_date and self.completed_date < self.started_date:
            raise ValueError("completed_date is before started_date")
        return self
