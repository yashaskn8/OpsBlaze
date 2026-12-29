import json
from pathlib import Path

import pytest

from scripts.genesis3_nodes_grade import DOCS, cases, digest, grade, incumbent


def test_hidden_hotspot_has_same_visible_reply_as_cold_twin():
    sample = list(cases(4096, 1))
    hidden = [case for case in sample if case.kind == "hidden"]
    assert any(a.body == b.body and a.truth != b.truth for a in hidden for b in hidden)
    for case in hidden:
        assert case.expected == (None, None, None)


def test_incumbent_rounds_before_detection_and_uses_first_node():
    body = {
        "nodes": {
            "a": {
                "fs": {"total": {"total_in_bytes": 100000, "available_in_bytes": 8001}},
                "jvm": {"mem": {"heap_used_percent": 2}},
            },
            "b": {"jvm": {"mem": {"heap_used_percent": 100}}},
        }
    }
    assert incumbent(body, {}) == (False, True, 0)
    body["nodes"] = dict(reversed(body["nodes"].items()))
    assert incumbent(body, {}) == (True, None, 0)


def test_negative_controls_fail_grade_and_silent_abstention_is_a_miss():
    def silent(body, health):
        return None, None, None

    results = grade({"silent": silent, "first": incumbent}, 4096, 1)
    for method in results.values():
        assert not method["passes"]
    assert results["first"]["order_sensitive_cases"] > 0
    assert results["silent"]["all"]["heap"]["misses"] > 0
    assert results["silent"]["all"]["heap"]["false_clears"] == 0
    assert results["first"]["all"]["fs"]["false_alerts"] > 0


def test_malformed_method_response_cannot_disappear():
    with pytest.raises(ValueError):
        grade({"invalid": lambda body, health: (2, False, 0)}, 4096, 1)


def test_locked_results_include_each_abstention_and_every_permutation():
    protocol = DOCS / "nodes_protocol.json"
    plan = json.loads(protocol.read_bytes())
    report = json.loads((DOCS / "nodes_results.json").read_bytes())
    assert report["protocol_sha256"] == digest(protocol)
    assert plan["grader_sha256"] == digest(Path("scripts/genesis3_nodes_grade.py"))
    assert (
        not report["production_accepted"] and not report["real_world_effect_authorized"]
    )
    results = report["results"]
    assert {name for name, result in results.items() if result["passes"]} == {
        "candidate"
    }
    for result in results.values():
        assert result["base_cases"] == 16 * 3 * 3 * 18
        assert result["calls"] == 16 * 3 * 3 * (14 * 6 + 2 * 2 + 2)
        for scores in result["all"].values():
            assert scores["detections"] + scores["misses"] == 8640
            assert (
                sum(
                    scores[key]
                    for key in (
                        "detections",
                        "false_clears",
                        "false_alerts",
                        "true_clears",
                        "unknown",
                    )
                )
                == result["calls"]
            )
    for metric in ("heap", "fs"):
        scores = results["candidate"]["all"][metric]
        assert scores["observable_misses"] == scores["false_clears"] == 0
        assert scores["misses"] == 864
        assert scores["detections"] == results["max"]["all"][metric]["detections"]
        assert results["max"]["all"][metric]["false_clears"] > 0
