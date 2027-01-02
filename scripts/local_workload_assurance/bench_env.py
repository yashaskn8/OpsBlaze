"""Portable fixture environment; no hidden absolute paths."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path


def source_root() -> Path:
    explicit = os.environ.get("OPSBLAZE_BENCH_SOURCE_ROOT")
    candidates = (
        [Path(explicit)] if explicit else list(Path(__file__).resolve().parents)
    )
    for p in candidates:
        q = p.resolve()
        if (q / "backend/operational_review.py").is_file() and (
            q / "backend/investigator/multimodal_fusion.py"
        ).is_file():
            return q
    raise RuntimeError("OpsBlaze source root not found; set OPSBLAZE_BENCH_SOURCE_ROOT")


ROOT = source_root()
sys.path.insert(0, str(ROOT))


def output_dir() -> Path:
    value = os.environ.get("OPSBLAZE_BENCH_OUTPUT_DIR")
    if not value:
        raise RuntimeError(
            "set OPSBLAZE_BENCH_OUTPUT_DIR or invoke run_all.py --output-dir"
        )
    p = Path(value).resolve()
    if p == ROOT or ROOT in p.parents:
        raise RuntimeError("fixture receipts must stay outside source tree")
    p.mkdir(parents=True, exist_ok=True)
    return p


def source_identity() -> dict:
    names = (
        "backend/operational_review.py",
        "backend/alert_triage.py",
        "backend/monitoring_projection.py",
        "backend/investigator/multimodal_fusion.py",
        "backend/investigator/multimodal_rca.py",
    )
    hashes = {n: hashlib.sha256((ROOT / n).read_bytes()).hexdigest() for n in names}
    reported = os.environ.get("OPSBLAZE_BENCH_REPORTED_ARCHIVE_COMMIT")
    commit = None
    dirty = None
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and Path(proc.stdout.strip()).resolve() == ROOT:
        rev = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        commit = rev.stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(ROOT), "status", "--porcelain", "--", "backend"],
            capture_output=True,
            text=True,
            check=True,
        )
        dirty = bool(status.stdout.strip())
    return {
        "verified_local_git_head": commit,
        "backend_worktree_dirty": dirty,
        "reported_archive_commit": reported,
        "observed_backend_module_sha256": hashes,
    }


SOURCE = source_identity()
