"""DuckDB storage for the canonical schema.

Tables are generated from the Pydantic models, so the schema has one source of
truth. Saving is an upsert by id: re-running an adapter replaces its records.
check_links() runs the checks a single model can't: does every reference point
to a real record in the same project, and is no finding paired with a plan
version submitted after it was written?
"""

from __future__ import annotations

import json
import types
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Annotated, Union, get_args, get_origin

import duckdb
from pydantic import BaseModel

from noetic.schema import Finding, Project, Regulation, ReviewCycle, SheetRevision

TABLES: dict[type[BaseModel], str] = {
    Project: "projects",
    ReviewCycle: "review_cycles",
    SheetRevision: "sheet_revisions",
    Finding: "findings",
    Regulation: "regulations",
}

_SQL_TYPES = {str: "VARCHAR", int: "INTEGER", float: "DOUBLE", bool: "BOOLEAN",
              date: "DATE"}


def _base_type(annotation) -> type:
    """Unwrap Optional[...] and Annotated[...] down to the plain Python type."""
    while True:
        origin = get_origin(annotation)
        if origin is Annotated:
            annotation = get_args(annotation)[0]
        elif origin in (Union, types.UnionType):
            annotation = next(a for a in get_args(annotation) if a is not type(None))
        else:
            return annotation


def _sql_type(name: str, annotation) -> str:
    if name == "sources":
        return "JSON"
    t = _base_type(annotation)
    if isinstance(t, type) and issubclass(t, Enum):
        return "VARCHAR"
    return _SQL_TYPES[t]


def connect(path: str | Path = "noetic.duckdb") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(path))
    for model, table in TABLES.items():
        cols = [f"{n} {_sql_type(n, f.annotation)}"
                + (" PRIMARY KEY" if n == "id" else "")
                for n, f in model.model_fields.items()]
        con.execute(f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(cols)})")
        for col in cols:  # fields added to a model later become new, empty columns
            if not col.endswith("PRIMARY KEY"):
                con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col}")
    return con


def save(con: duckdb.DuckDBPyConnection, records: list[BaseModel]) -> int:
    """Upsert records (all of one model type). Returns the number saved."""
    if not records:
        return 0
    model = type(records[0])
    if any(type(r) is not model for r in records):
        raise TypeError("save() takes records of a single model type")
    names = list(model.model_fields)
    rows = []
    for r in records:
        d = r.model_dump()
        d["sources"] = json.dumps(d["sources"])
        rows.append([d[n].value if isinstance(d[n], Enum) else d[n] for n in names])
    con.executemany(
        f"INSERT OR REPLACE INTO {TABLES[model]} ({', '.join(names)}) "
        f"VALUES ({', '.join('?' * len(names))})",
        rows,
    )
    return len(rows)


def load(con: duckdb.DuckDBPyConnection, model: type[BaseModel],
         where: str = "", params: list | None = None) -> list[BaseModel]:
    """Load records back as validated models. `where` is an optional SQL filter."""
    sql = f"SELECT * FROM {TABLES[model]}" + (f" WHERE {where}" if where else "")
    cur = con.execute(sql + " ORDER BY id", params or [])
    cols = [c[0] for c in cur.description]
    out = []
    for row in cur.fetchall():
        d = dict(zip(cols, row))
        d["sources"] = json.loads(d["sources"])
        out.append(model(**d))
    return out


# --------------------------------------------------------------- link checks

_CHECKS = {
    "cycle_without_project": """
        SELECT c.id FROM review_cycles c
        LEFT JOIN projects p ON p.id = c.project_id WHERE p.id IS NULL""",
    "sheet_without_project": """
        SELECT s.id FROM sheet_revisions s
        LEFT JOIN projects p ON p.id = s.project_id WHERE p.id IS NULL""",
    "sheet_cycle_wrong_or_missing": """
        SELECT s.id FROM sheet_revisions s
        LEFT JOIN review_cycles c ON c.id = s.cycle_id
        WHERE s.cycle_id IS NOT NULL AND (c.id IS NULL OR c.project_id <> s.project_id)""",
    "duplicate_sheet_revision": """
        SELECT min(id) FROM sheet_revisions
        GROUP BY project_id, sheet_number, revision HAVING count(*) > 1""",
    "finding_without_project": """
        SELECT f.id FROM findings f
        LEFT JOIN projects p ON p.id = f.project_id WHERE p.id IS NULL""",
    "finding_cycle_wrong_or_missing": """
        SELECT f.id FROM findings f
        LEFT JOIN review_cycles c ON c.id = f.cycle_id
        WHERE c.id IS NULL OR c.project_id <> f.project_id""",
    "finding_revision_wrong_or_missing": """
        SELECT f.id FROM findings f
        LEFT JOIN sheet_revisions s ON s.id = f.plan_revision_id
        WHERE f.plan_revision_id IS NOT NULL
          AND (s.id IS NULL OR s.project_id <> f.project_id)""",
    # Leak checks: the paired plan version must not postdate the review that commented on it.
    "finding_revision_from_later_cycle": """
        SELECT f.id FROM findings f
        JOIN review_cycles fc ON fc.id = f.cycle_id
        JOIN sheet_revisions s ON s.id = f.plan_revision_id
        JOIN review_cycles sc ON sc.id = s.cycle_id
        WHERE sc.discipline = fc.discipline AND sc.cycle_number > fc.cycle_number""",
    "finding_revision_submitted_after_review": """
        SELECT f.id FROM findings f
        JOIN review_cycles fc ON fc.id = f.cycle_id
        JOIN sheet_revisions s ON s.id = f.plan_revision_id
        WHERE s.submitted_date > coalesce(fc.completed_date, fc.started_date)""",
}


def check_links(con: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    """Run every cross-record check. Returns {check name: [offending ids]};
    an empty dict means everything links up."""
    problems = {}
    for name, sql in _CHECKS.items():
        ids = [r[0] for r in con.execute(sql).fetchall()]
        if ids:
            problems[name] = sorted(ids)
    return problems
