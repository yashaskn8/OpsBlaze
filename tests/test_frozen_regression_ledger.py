"""Contract cases for the independent test ledger, not operational effectiveness."""

import hashlib
import json

import pytest

from scripts.aggregate_frozen_regression import assess, combine


def _cohort(root, name, nodes, entries):
    path = root / name
    path.mkdir()
    selection = "".join(n + "\n" for n in nodes).encode()
    (path / "collected.txt").write_bytes(selection)
    (path / "collection.json").write_text(
        json.dumps(
            {"nodes": len(nodes), "sha256": hashlib.sha256(selection).hexdigest()}
        )
    )
    (path / "session.json").write_text(json.dumps({"pytest_exit": 0}))
    chunks = []
    for node, when, outcome, subtest in entries:
        chunks.append(
            json.dumps(
                {
                    "node": node,
                    "when": when,
                    "outcome": outcome,
                    "subtest": subtest,
                    "seconds": 1.0,
                }
            )
        )
    (path / "phases.jsonl").write_text("\n".join(chunks) + "\n")
    return path


def _regular(node):
    return [(node, p, "passed", False) for p in ("setup", "call", "teardown")]


def test_no_pass_from_missing_teardown_or_duplicate_primary(tmp_path):
    entries = (
        _regular("complete")
        + _regular("incomplete")[:-1]
        + _regular("dup")
        + [("dup", "call", "passed", False)]
    )
    part = assess(_cohort(tmp_path, "a", ["complete", "incomplete", "dup"], entries))
    assert part["counts"] == {"passed": 1, "incomplete": 2}


def test_separates_setup_call_subtest_and_skip(tmp_path):
    es = [
        ("e", "setup", "failed", False),
        ("s", "setup", "skipped", False),
        ("f", "call", "failed", False),
    ]
    es += _regular("sub") + [("sub", "call", "failed", True)]
    part = assess(_cohort(tmp_path, "a", ["e", "s", "f", "sub"], es))
    assert part["counts"] == {"error": 1, "skipped": 1, "failed": 2}
    assert part["subtest_reports"] == 1


def test_rejects_cross_category_overlap_and_untracked_ids(tmp_path):
    a = _cohort(tmp_path, "a", ["one"], _regular("one"))
    b = _cohort(tmp_path, "b", ["one"], _regular("one"))
    with pytest.raises(ValueError, match="multiple"):
        combine({"a": a, "b": b}, "x", "y")
    c = _cohort(tmp_path, "c", ["one"], _regular("other"))
    with pytest.raises(ValueError, match="unregistered"):
        assess(c)
