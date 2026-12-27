"""Outcome-free, paired development replay. Requires pre-downloaded pinned local observations."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from scripts.run_titan_omega_xi_openrca import _extract_bank_date_cases, _extract_telecom_date_cases

MANIFEST = ROOT / "docs/engineering/omega_xiii_rca/observed_trace_dev_inputs.json"
DATES = {"Bank": "2021_03_09", "Telecom": "2020_05_26"}


def verified(path: Path, receipt: dict) -> str:
    size = path.stat().st_size
    if size != receipt["bytes"] or not 0 < size <= 4 * 1024**3:
        raise ValueError("local input length mismatch")
    strong = hashlib.sha256()
    git_blob = None if receipt["sha256"] else hashlib.sha1(
        b"blob " + str(size).encode("ascii") + b"\0", usedforsecurity=False)
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            strong.update(block)
            if git_blob is not None:
                git_blob.update(block)
    if ((git_blob is None and strong.hexdigest() != receipt["sha256"])
            or (git_blob is not None and git_blob.hexdigest() != receipt["blob_oid"])):
        raise ValueError("local input identity mismatch")
    return strong.hexdigest()


def predict(root: Path, catalog: Path, system: str) -> dict:
    manifest = json.loads(MANIFEST.read_text())
    catalogue = catalog.read_bytes()
    if hashlib.sha256(catalogue).hexdigest() != manifest["catalogue_sha256"]:
        raise ValueError("outcome-free incident catalogue mismatch")
    day = DATES[system]
    rows = [r for r in json.loads(catalogue) if r["system"] == system.lower()]
    if not rows or any(r.keys() != {"case_id", "system", "inject_time"} for r in rows):
        raise ValueError("invalid blinded evaluation population")
    directory = root / (system + "_" + day)
    sources = {Path(src).name: (src, spec) for src, spec in manifest["files"].items()
               if src.startswith(f"{system}/telemetry/{day}/")}
    receipts = {name: verified(directory / name, spec) for name, (_, spec) in sources.items()}

    def local_only(url: str, dest: Path) -> str:
        src, _ = sources[dest.name]
        if dest != directory / dest.name or not url.endswith("/" + src):
            raise ValueError("unregistered modality")
        return receipts[dest.name]

    extract = _extract_bank_date_cases if system == "Bank" else _extract_telecom_date_cases
    cases, used = extract(day, rows, directory, fetch=local_only, include_observed_traces=True)
    if used != receipts or [r["case_id"] for r in cases] != [r["case_id"] for r in rows]:
        raise ValueError("incomplete or unpaired input population")

    predictions = []
    for case in cases:
        results = {}
        v4 = CausalEngineConfig.omega_xi_v4()
        for name, trace, config in (("v4", "trace_v2", v4),
                                    ("v5", "trace_v2", CausalEngineConfig.omega_xii_v5()),
                                    ("observed_v4", "observed_trace", v4)):
            out = rank_causal_case(candidates=case["candidates"], series_by_column=case["series"],
                                   log_v2=case["log_v2"], trace_v2=case[trace], config=config)
            results[name] = {"ranking": out["ranking"], "abstain": out["abstain"]}
        predictions.append({"case_id": case["case_id"], "inject_time": case["inject_time"],
                            "candidates": case["candidates"],
                            "observations": case["observed_trace"]["observation_counts"],
                            "source_rows": case["telemetry_counts"], "methods": results})
    return {"scope": "exploratory DEV; not held or external production qualification",
            "system": system, "date": day, "catalogue_sha256": manifest["catalogue_sha256"],
            "snapshot": manifest["revision"], "files_sha256": receipts, "cases": predictions}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("catalogue", type=Path)
    parser.add_argument("system", choices=DATES)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = predict(args.root, args.catalogue, args.system)
    with args.output.open("x", encoding="utf-8") as fh:
        json.dump(result, fh, sort_keys=True, indent=2, allow_nan=False)
        fh.write("\n")
