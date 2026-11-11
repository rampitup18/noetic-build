from datetime import date

import pytest
from pydantic import BaseModel, ValidationError

from noetic.schema import (Day, FindingKind, FindingStatus, Record, RecordId,
                           SourceRef, Text, make_id)

SHA = "a" * 64


class Probe(BaseModel):
    id: RecordId | None = None
    text: Text = None
    day: Day = None


def test_make_id():
    assert make_id("san_antonio", " COM-PRJ-APP26-39800001 ") == \
        "san_antonio:COM-PRJ-APP26-39800001"
    with pytest.raises(ValueError):
        make_id("San Antonio", "X")
    with pytest.raises(ValueError):
        make_id("austin", "  ")


def test_record_id_validation():
    assert Probe(id="austin:SP-02-0319C").id == "austin:SP-02-0319C"
    for bad in ["SP-02-0319C", "Austin:X", "austin:"]:
        with pytest.raises(ValidationError):
            Probe(id=bad)


def test_text_nulls_become_none():
    for v in ["NULL", "null", "", "   ", "N/A"]:
        assert Probe(text=v).text is None
    assert Probe(text="  Main St ").text == "Main St"


def test_both_sa_date_formats_agree():
    assert Probe(day="7/20/2020").day == Probe(day="2020-07-20").day == date(2020, 7, 20)
    assert Probe(day="NULL").day is None
    with pytest.raises(ValidationError):
        Probe(day="20th July")


def test_source_ref():
    assert SourceRef(sha256=SHA, row=2).row == 2
    with pytest.raises(ValidationError):
        SourceRef(sha256="not-a-hash")
    with pytest.raises(ValidationError):
        SourceRef(sha256=SHA, page=0)


def test_record_requires_source_and_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        Record(sources=[])
    with pytest.raises(ValidationError):
        Record(sources=[SourceRef(sha256=SHA)], typo_field=1)
    assert Record(sources=[{"sha256": SHA, "page": 3}]).sources[0].page == 3


def test_enums_reject_unknown_values():
    assert FindingKind("condition") is FindingKind.CONDITION
    with pytest.raises(ValueError):
        FindingKind("comment")
    with pytest.raises(ValueError):
        FindingStatus("resolved")  # must pick answered OR cleared explicitly
