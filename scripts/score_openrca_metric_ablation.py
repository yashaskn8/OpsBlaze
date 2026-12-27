"""Score the unchanged two-day DEV metric-only export without reconstructing telemetry."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.score_openrca_dev_predictions import CATALOG, DATES, adjudicate, pinned


def score(catalog, truth_dir, combined, expected):
    original = json.loads(pinned(combined, expected))
    if original["catalogue_sha256"] != CATALOG or len(original["cases"]) != 28:
        raise ValueError("changed catalogue or unmatched denominator")
    if {r["system"].lower() for r in original["cases"]} != set(DATES):
        raise ValueError("unexpected system")
    methods = {"v4", "v5", "published_baro", "guarded_baro_v4"}
    if any(set(r["methods"]) != methods for r in original["cases"]):
        raise ValueError("inconsistent candidate set")
    with TemporaryDirectory() as d:
        paths, pins = {}, {}
        for system in DATES:
            data = {
                "catalogue_sha256": CATALOG,
                "system": system,
                "cases": [
                    r for r in original["cases"] if r["system"].lower() == system
                ],
            }
            paths[system] = Path(d) / (system + ".json")
            blob = json.dumps(
                data, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
            paths[system].write_bytes(blob)
            pins[system] = hashlib.sha256(blob).hexdigest()
        out = adjudicate(catalog, paths, pins, truth_dir)
    out["source_export_sha256"] = expected
    out["source_telemetry_sha256"] = original["files_sha256"]
    out["scope"] = (
        "Exposed DEV dates: 28 aligned case IDs, five metric objects; not full multimodal RCA, a protected holdout or evidence of production effectiveness."
    )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for nm in ("catalog", "truth_dir", "combined"):
        p.add_argument(nm, type=Path)
    p.add_argument("sha")
    a = p.parse_args()
    print(
        json.dumps(
            score(a.catalog, a.truth_dir, a.combined, a.sha),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
