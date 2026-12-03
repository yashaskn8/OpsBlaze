"""Tests ensuring authoritative gate definitions and numerical evidence match."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def test_qualification_evidence_and_gate_definitions_are_consistent() -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "check_qualification_evidence.py"
    spec = importlib.util.spec_from_file_location("check_qualification_evidence", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.check_evidence_consistency() == []
