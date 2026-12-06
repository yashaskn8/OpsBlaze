"""Tests ensuring authoritative gate definitions and numerical evidence match."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path


def _load_checker():
    script = Path(__file__).resolve().parents[1] / "scripts" / "check_qualification_evidence.py"
    spec = importlib.util.spec_from_file_location("check_qualification_evidence", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_qualification_evidence_and_gate_definitions_are_consistent() -> None:
    assert _load_checker().check_evidence_consistency() == []


def test_evidence_checker_rejects_stale_constraints_and_unblocked_closure(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    copy_root = tmp_path / "repo"
    copy_root.mkdir()
    shutil.copy2(repo / "alembic.ini", copy_root / "alembic.ini")
    shutil.copytree(repo / "migrations", copy_root / "migrations")
    (copy_root / "CONSTRAINTS.md").write_text("stale head only\n", encoding="utf-8")
    (copy_root / "docs" / "engineering" / "repolens-integration").mkdir(parents=True)
    for rel in (
        "docs/production-acceptance-gates.md",
        "docs/engineering/V1_COMMUNITY_ACCEPTANCE_MATRIX.md",
        "docs/engineering/G1_G6_CLOSURE_AND_HANDOFF.md",
        "docs/engineering/repolens-integration/G1_G6_EVIDENCE_MATRIX.md",
        "docs/engineering/repolens-integration/QUALIFICATION_REPORT.md",
        "docs/engineering/repolens-integration/evaluation_results.json",
        "docs/engineering/repolens-integration/overhead_benchmark.json",
    ):
        shutil.copy2(repo / rel, copy_root / rel)
    closure = copy_root / "docs/engineering/G1_G6_CLOSURE_AND_HANDOFF.md"
    closure.write_text(
        closure.read_text(encoding="utf-8").replace("| **`BLOCKED`** |", "| **`PASS`** |", 1),
        encoding="utf-8",
    )
    errors = _load_checker().check_evidence_consistency(copy_root)
    assert any("CONSTRAINTS.md" in err for err in errors)
    assert any("G1_G6_CLOSURE_AND_HANDOFF.md must keep G1 BLOCKED" in err for err in errors)
