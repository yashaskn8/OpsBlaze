"""Evidence admission, not another evaluation of the development or held labels."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.audit_smd_exposure import audit

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "engineering"


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def candidate(path, pairs):
    return write(path, {"run": {"machines": [k for k, _ in pairs],
        "files": [{"role": "test_label", "machine": k, "sha256": v} for k, v in pairs]}})


def historical(path, pairs):
    return write(path, {"label_sha256": dict(pairs), "machines": {k: {} for k, _ in pairs}})


def test_actual_xix_gate_matches_both_older_archives_and_fails_cli():
    paths = [DOCS / "omega_xix" / "DATASET_PROVENANCE.json", "newly_acquired_unseen_smd_6",
             DOCS / "TITAN_OMEGA_XIII_EXTERNAL_SMD.json", DOCS / "OMEGA_XIV_SMD_PAIRED_RESULTS.json"]
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "audit_smd_exposure.py"), *map(str, paths)],
        capture_output=True, text=True, check=False, timeout=15,
    )
    assert completed.returncode == 1
    result = json.loads(completed.stdout)
    recorded = json.loads((DOCS / "omega_xix" / "SMD_EXPOSURE_ERRATUM.json").read_text())
    assert result["rows"] == recorded["rows"]
    assert result["units_with_same_id_and_label"] == result["units"] == 6
    assert result["exposure_gate"] == "BLOCKED"
    assert {row["matches"][0]["prior_receipt"] for row in result["rows"]} == {p.name for p in paths[2:]}


@pytest.mark.parametrize(("unit", "digest", "reason"), [
    ("original", "a" * 64, "same_unit_and_label"),
    ("original", "b" * 64, "previous_unit_different_label"),
    ("renamed", "a" * 64, "label_collision_review_required"),
    ("distinct", "b" * 64, None),
])
def test_unit_or_label_reuse_is_not_a_fresh_result(tmp_path, unit, digest, reason):
    source = candidate(tmp_path / "candidate.json", [(unit, digest)])
    prior = historical(tmp_path / "prior.json", [("original", "a" * 64)])
    result = audit(source, "run", [prior])
    matches = result["rows"][0]["matches"]
    assert [m["reason"] for m in matches] == ([reason] if reason else [])
    assert result["exposure_gate"] == ("BLOCKED" if reason else "NO_OVERLAP_IN_SUPPLIED_RECEIPTS")


@pytest.mark.parametrize("defect", ["missing_label", "duplicate_digest_record", "empty_priors", "bad_hash",
                                    "historical_missing_unit", "duplicate_json_key"])
def test_incomplete_or_ambiguous_manifests_never_pass_a_gate(tmp_path, defect):
    src = candidate(tmp_path / "candidate.json", [("new", "b" * 64)])
    hist = historical(tmp_path / "prior.json", [("old", "a" * 64)])
    cohort = json.loads(src.read_text())
    if defect == "missing_label":
        cohort["run"]["files"].clear()
    elif defect == "duplicate_digest_record":
        cohort["run"]["files"] *= 2
    elif defect == "bad_hash":
        cohort["run"]["files"][0]["sha256"] = "not-a-digest"
    elif defect == "historical_missing_unit":
        write(hist, {"label_sha256": {}, "machines": {"old": {}}})
    elif defect == "duplicate_json_key":
        hist.write_text('{"machines":{},"machines":{}}')
    write(src, cohort)
    with pytest.raises(ValueError):
        audit(src, "run", [] if defect == "empty_priors" else [hist])
