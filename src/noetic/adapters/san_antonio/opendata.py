"""San Antonio, Open Data SA (CKAN) acquisition.

Downloads the catalog entry for each dataset (package_show JSON) first, then
every resource the catalog lists. The catalog JSON is stored in the raw store
too, so we keep a record of what the city said each file was, and when it
last changed, at the time we downloaded it.

Run:  uv run python -m noetic.adapters.san_antonio.opendata
"""

from __future__ import annotations

import json
from pathlib import Path

from noetic import rawstore
from noetic.fetch import Fetcher

CITY = "san_antonio"
SOURCE = "opendata_sa"
CKAN_API = "https://data.sanantonio.gov/api/3/action/package_show?id={}"

# Dataset slugs on data.sanantonio.gov
DATASETS = [
    "building-permits",          # permits issued, applications submitted, dictionary
    "preliminary-plan-reviews",  # preliminary plan review meetings, dictionary
]


def acquire(
    datasets: list[str] = DATASETS, *, root: Path = rawstore.DEFAULT_ROOT,
    fetcher: Fetcher | None = None,
) -> list[dict]:
    """Download catalog + all resources. Returns one result row per file."""
    f = fetcher or Fetcher(source=SOURCE, city=CITY, root=root, timeout=600)
    results = []
    try:
        for slug in datasets:
            cat_sha = f.fetch(CKAN_API.format(slug), native_id=slug,
                              note="ckan package_show")
            results.append({"dataset": slug, "file": "(catalog)", "sha256": cat_sha})
            if cat_sha is None:
                continue
            pkg = json.loads(rawstore.open_raw(cat_sha, f.root))["result"]
            for res in pkg["resources"]:
                sha = f.fetch(
                    res["url"],
                    native_id=f"{slug}/{res['id']}",
                    note=f"{res.get('format')} | {res.get('name')} | "
                         f"city last_modified={res.get('last_modified')}",
                )
                results.append({"dataset": slug, "file": res.get("name"),
                                "format": res.get("format"), "sha256": sha})
    finally:
        if fetcher is None:
            f.close()
    return results


if __name__ == "__main__":
    for r in acquire():
        status = r["sha256"][:12] if r["sha256"] else "FAILED"
        print(f"{status:14} {r['dataset']:26} {r.get('format') or '':5} {r['file']}")
