"""Canonical, city-neutral schema.

Every city adapter converts its data into these models; every export reads
from them. Nothing here may depend on one city's format.

2.1: shared building blocks — IDs, source links, fixed value lists, and the
cleaned value types (text, dates) every model uses.
2.2: Project, ReviewCycle, and coordinate conversion.
2.3: Finding, SheetRevision.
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


def clean_date(v: object) -> object:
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
Day = Annotated[date | None, BeforeValidator(clean_date)]
Num = Annotated[float | None, BeforeValidator(_clean_text)]
# range applies to the number only, so an explicit None stays valid
Longitude = Annotated[Annotated[float, Field(ge=-180, le=180)] | None,
                      BeforeValidator(_clean_text)]
Latitude = Annotated[Annotated[float, Field(ge=-90, le=90)] | None,
                     BeforeValidator(_clean_text)]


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
    """One case / permit application. Austin: one Plan Review or Site Plan case.
    San Antonio: one Accela record (e.g. Commercial Project Application)."""

    id: RecordId
    city: str
    native_id: str
    record_type: Text = None      # SA "PERMIT TYPE"; Austin SUB_TYPE
    name: Text = None
    work_type: Text = None        # city's own words; SA applications: the ticked permit types
    description: Text = None      # scope of work; SA "Scope of Work", Austin folder description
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


class SheetRevision(Record):
    """One version of one plan sheet.
    Austin: file ~002(1) -> revision 1. San Antonio: a sheet re-uploaded in a new Review Package."""

    id: RecordId
    project_id: RecordId
    sheet_number: str             # label on the drawing, e.g. "C3.0"
    revision: int = Field(ge=0)   # 0 = first submitted version
    title: Text = None
    document_type: Text = None    # SA "Site Plan", "Tree Preservation Plan"...
    cycle_id: RecordId | None = None  # submission/package this version was part of
    submitted_date: Day = None

    @model_validator(mode="after")
    def _has_page(self) -> Self:
        if not any(s.page for s in self.sources):
            raise ValueError("a sheet revision must point to a page in its source file")
        return self


class Finding(Record):
    """One reviewer comment. Austin: a numbered item in an MCR. San Antonio: one Issue,
    Condition or Note record."""

    id: RecordId
    project_id: RecordId
    cycle_id: RecordId            # the review round it was written in
    kind: FindingKind
    text: str = Field(min_length=1)
    native_number: Text = None    # e.g. MCR item "FIRE 3", SA issue number
    citation: Text = None         # code section exactly as the reviewer wrote it
    sheet_number: Text = None     # sheet the comment refers to, if any
    plan_revision_id: RecordId | None = None  # the version it was written AGAINST, never a later fix
    status: FindingStatus = FindingStatus.UNKNOWN
    applicant_response: Text = None
    is_synthetic: bool = False    # True for Austin comments translated to another city's rules

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.applicant_response and self.status is FindingStatus.OPEN:
            raise ValueError("finding has an applicant response but status is open")
        return self

    @property
    def is_eval_label(self) -> bool:
        """Only real Issues are ground truth. Conditions/Notes are not errors;
        synthetic findings never enter evaluation."""
        return self.kind is FindingKind.ISSUE and not self.is_synthetic


def regulation_id(city: str, code: str, edition: str | None, section: str | None) -> str:
    """e.g. "san_antonio:IBC 2024 1006.2.1"; code-level records have no section."""
    return make_id(city, " ".join(x for x in (code, edition, section) if x))


class Regulation(Record):
    """A code a city enforces (section empty), or one section of it that is cited.
    Numbers, titles and editions only: model-code text (ICC, NFPA) is copyrighted
    and never stored. edition is None when no stored source states it."""

    id: RecordId
    city: str
    code: str                     # "IBC", "UPC", "NEC", "UDC", "LDC", "SA Information Bulletin"
    edition: Text = None          # "2024"; None = not stated by any stored source
    section: Text = None          # "1006.2.1", "35-523"
    title: Text = None
    note: Text = None             # e.g. effective dates, conflicting evidence

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.id != regulation_id(self.city, self.code, self.edition, self.section):
            raise ValueError(f"id {self.id!r} does not match city + code + edition + section")
        return self
