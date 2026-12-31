import pytest

from scripts.genesis13_enterprise_acquire import ranges, validate_range


def test_openrca_requires_correct_range_and_complete_body():
    blocks = list(ranges(2_000_000_000))
    assert len(blocks) == 32 and blocks[0][0] == 0
    assert blocks[-1][1] < 2_000_000_000
    assert sum(b - a + 1 for a, b in blocks) <= 64 * 1024**2
    validate_range("bytes 0-9/20", 10, 0, 9, 20)
    for header, size in [(None, 10), ("bytes 1-10/20", 10), ("bytes 0-9/20", 9)]:
        with pytest.raises(ValueError):
            validate_range(header, size, 0, 9, 20)


def test_propagation_requires_matched_transactions_and_handles_contradiction():
    from scripts.genesis13_enterprise_model import Evidence, infer, spans

    service = {
        "a": Evidence(metric=3),
        "b": Evidence(metric=2),
        "c": Evidence(metric=0),
    }
    edges = {}
    spans(
        [
            ("t", "a", "1", "", 1, 150, False),
            ("t", "b", "2", "1", 2, 145, True),
            ("u", "c", "3", "1", 2, 5, True),
        ],
        edges,
    )
    assert edges == {("a", "b"): 1}
    service["b"].trace = 9
    result = infer(service, edges)
    assert result["order"][0] == "b"
    assert result["missing_log"] and not result["missing_trace"]
    service["c"].log = 12
    assert infer(service, edges)["conflict"]


def test_unseen_roots_unranked():
    from scripts.genesis13_enterprise_model import grade

    assert grade([["a"], ["a", "b"], []], ["a", "b", "c"]) == {
        "n": 3,
        "top1": 1,
        "top3": 2,
        "top5": 2,
        "mrr": 0.5,
        "present": 2,
    }


def test_fit_uses_only_source_features_and_masks_identifiers():
    import numpy as np

    from scripts.genesis13_enterprise_model import fit_transfer, transfer_order

    source = [({"r": [3, 1], "o": [0, 0]}, "r")] * 10
    model = fit_transfer(source)
    assert transfer_order(model, {"a": [0, 0], "b": [3, 1]}) == ["b", "a"]
    assert np.isfinite(model.feature_importances_).all()
    with pytest.raises(ValueError):
        fit_transfer([({"o": [0, 0]}, "missing")])


def test_partial_transactions_duplicate_spans_and_overlapping_children():
    from scripts.genesis13_enterprise_model import spans

    graph = {}
    records = spans(
        [
            ("t", "caller", "1", "", 0.0, 10.0, False),
            ("t", "server", "2", "1", 1.0, 6.0, False),
            ("t", "server", "3", "1", 3.0, 5.0, True),
            ("t", "server", "4", "1", 3.0, -1.0, False),
            ("t", "server", "5", "1", 4.0, 1.0, True),
            ("t", "server", "5", "1", 4.0, 2.0, True),
            ("t", "other", "7", "1", 11.0, 1.0, False),
        ],
        graph,
    )
    assert records[0] == ("caller", 3.0, False)
    assert graph == {("caller", "server"): 2}
    assert len(records) == 4


def test_absent_and_irregular_modality_is_unknown():
    from scripts.genesis13_enterprise import seconds, supplement
    from scripts.genesis13_enterprise_model import Evidence, infer

    service = {"s": Evidence()}
    supplement(
        service, {("s", "log"): ([0] * 5, [1] * 4), ("s", "trace"): ([1] * 5, [3] * 5)}
    )
    result = infer(service, {})
    assert result["missing_log"] and not result["missing_trace"]
    assert result["roots"] == ["s"]
    assert seconds("1600000000123") == 1600000000.123
    with pytest.raises(ValueError):
        seconds("nan")


def test_pinned_roster_rejects_changed_metadata(tmp_path):
    from scripts.genesis13_enterprise import pinned_json

    target = tmp_path / "case.json"
    target.write_text('{"items": [1]}')
    import hashlib

    digest = hashlib.sha256(b'{"items":[1]}').hexdigest()
    assert pinned_json(target, digest) == {"items": [1]}
    target.write_text('{"items": [2]}')
    with pytest.raises(ValueError):
        pinned_json(target, digest)
