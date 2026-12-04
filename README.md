# noetic-build

This project turns San Antonio's public plan review data into a city-neutral model and exports it in Austin's open data format, so it can train and test Noetic, an AI plan reviewer built on Austin's review comments.

## Status (v1, Nov 2026)

| Step | What | Status |
| --- | --- | --- |
| 1 | Raw store: every downloaded file kept untouched, named by its SHA-256, with a manifest of where and when it came from | Done |
| 2 | Common model: projects, review rounds, sheet revisions, findings, regulations ([schema.py](src/noetic/schema.py)) | Done |
| 3 | San Antonio data: 1,788 commercial projects from 2026, 41,354 review rounds, 5,797 public reviewer reasons | Done |
| 4 | Export A: SA in Austin's Plan Review Cases and Site Plan Cases format, round-trip checked both ways | Done |
| 5 | Export B: train and eval set split by time, sites grouped, leak checks, baseline | Done |
| 6 | Rule crosswalk: SA code sections cited by reviewers, mapped to Austin's codes | Done |
| 7 | Plan sets and full comment reports for 40 eval cases, through a Public Information Act request | Case list and intake ready, waiting on the city's files |
| 8 | Export in Noetic's comment-report format | Waiting on a sample from Noetic |

## Setup

Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest
```

## Run the pipeline

Each module can be run on its own. Downloads go to `raw/`, the database is `noetic.duckdb`, and exports go to `out/`. All three are ignored by git and can be rebuilt.

```sh
# San Antonio: download, then parse
uv run python -m noetic.adapters.san_antonio.opendata
uv run python -m noetic.adapters.san_antonio.permits
uv run python -m noetic.adapters.san_antonio.buildsa          # --sample N to test
uv run python -m noetic.adapters.san_antonio.processing_status

# Austin open data (needs a free Socrata app token, never stored)
SOCRATA_APP_TOKEN=... uv run python -m noetic.adapters.austin.opendata
uv run python -m noetic.adapters.austin.projects

# Exports and checks
uv run python -m noetic.exports.austin --out out/export_a/san_antonio
uv run python -m noetic.exports.roundtrip
uv run python -m noetic.exports.training --out out/export_b/san_antonio

# Rule crosswalk
uv run python -m noetic.crosswalk.citations
uv run python -m noetic.crosswalk.inventory
uv run python -m noetic.crosswalk.rules --out out/crosswalk

# Eval cases (Step 7)
uv run python -m noetic.eval_cases ingest path/to/delivery --request <request id>

# Check every stored file against its hash
uv run noetic-raw verify
```

[data/eval_cases.csv](data/eval_cases.csv) is the fixed record of the 40 main and 10 alternate cases requested from the city. `eval_cases select` won't overwrite it without `--force`.

## Layout

- [src/noetic/rawstore.py](src/noetic/rawstore.py) and [fetch.py](src/noetic/fetch.py): the raw store, and the only downloader (2 seconds between requests to the same host, generic User-Agent).
- [src/noetic/schema.py](src/noetic/schema.py) and [db.py](src/noetic/db.py): the common model and its DuckDB tables.
- [src/noetic/adapters/san_antonio/](src/noetic/adapters/san_antonio/): Open Data SA permits, and BuildSA record pages and processing status.
- [src/noetic/adapters/austin/](src/noetic/adapters/austin/): Austin open data (datasets n8ck-xkda and mavg-96ck).
- [src/noetic/exports/](src/noetic/exports/): the case-type crosswalk, Export A, the round-trip check and Export B.
- [src/noetic/crosswalk/](src/noetic/crosswalk/): code citations, the code inventory and the rule crosswalk.
- [src/noetic/eval_cases.py](src/noetic/eval_cases.py): eval case selection and records-request intake.

## Key decisions

- Public SA reviewer reasons are secondary labels. Primary labels will come from the full comment reports (Step 7).
- "Reviewed No Action" counts as approved.
- Eval is the latest 20% of submissions, from Sept 8, 2026. Projects at the same site never land in both train and eval.
- Boilerplate reasons (text used on 10 or more projects) don't count as specific. Emails and phone numbers are removed from exported comments.

## Data access rules

- Only public, logged-out pages are fetched, and nothing is fetched where robots.txt or the terms forbid it. Austin's AB+C portal (bot protection), sanantonio.gov (robots.txt) and Municode (no AI use) are not scraped.
- No code text (ICC or local) is stored, only section numbers.
- API tokens are read from the environment and never written to disk.
