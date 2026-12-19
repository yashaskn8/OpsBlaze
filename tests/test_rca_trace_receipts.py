import json

import pytest

from scripts.check_rca_trace_receipts import verify_receipts

FROZEN = ["a" * 64 + "  cases/a/traces.csv", "b" * 64 + "  cases/b/traces.csv"]


def receipt(cid, state, digest=None):
    return {
        "case_id": cid,
        "reasoning": json.dumps({
            "trace_request_input_state": state,
            "trace_request_diagnostics": {} if digest is None else {"input_sha256": digest},
        }),
    }


def test_only_complete_trace_reads_count_as_verified():
    assert verify_receipts(["a", "b"], FROZEN, [
        receipt("a", "complete", "a" * 64), receipt("b", "over_budget"),
    ]) == 1


@pytest.mark.parametrize("digest", [None, "b" * 64])
def test_complete_trace_receipt_must_match_its_frozen_input(digest):
    with pytest.raises(ValueError, match="does not match frozen input"):
        verify_receipts(["a", "b"], FROZEN, [
            receipt("a", "complete", digest), receipt("b", "over_budget"),
        ])


def test_partial_read_cannot_claim_a_complete_trace_fingerprint():
    with pytest.raises(ValueError, match="Unexpected full trace receipt"):
        verify_receipts(["a", "b"], FROZEN, [
            receipt("a", "over_budget", "a" * 64), receipt("b", "over_budget"),
        ])


@pytest.mark.parametrize("lines", [FROZEN[:1], [FROZEN[0], FROZEN[0]]])
def test_frozen_trace_manifest_must_cover_each_case_once(lines):
    with pytest.raises(ValueError, match="[Mm]anifest|duplicate"):
        verify_receipts(["a", "b"], lines, [])
