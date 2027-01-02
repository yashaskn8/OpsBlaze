"""Bound local codec preserves raw normalized payload and independent read scope."""
from dataclasses import replace
from datetime import timedelta
import json
from hashlib import sha256

import pytest

from backend.investigator.local_timing_codec import (
    MAX_LOCAL_TRACE_BYTES,
    decode_local_trace_record,
    encode_local_trace_record,
    replay_stored_local_timing_observation,
)
from test_local_timing_receipt import NOW, captured_and_bound


def canonical(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def test_canonical_complete_roundtrip_keeps_original_and_independent_scope():
    original, pin = captured_and_bound()
    raw = encode_local_trace_record(original, binding=pin, now=NOW)
    assert len(raw) > 512
    assert raw == canonical(json.loads(raw))
    assert decode_local_trace_record(raw, binding=pin) == original
    decoded = decode_local_trace_record(raw, binding=pin)
    decoded.payload["spans"][0]["budget_ms"] = 1
    assert decode_local_trace_record(raw,binding=pin).payload == original.payload
    assert encode_local_trace_record(original,binding=pin,now=NOW) == raw
    replay = replay_stored_local_timing_observation(raw, binding=pin, now=NOW)
    event, = replay["timing_events"]
    assert event["local_elapsed_ns"] == 15_000_000
    assert event["local_budget_ms"] == 10
    assert replay["observation"]["payload"] == original.payload
    assert replay["root_set_status"] == "NOT_ESTABLISHED"
    assert replay["causal_certificate"] is None
    assert not replay["auto_execute"] and not replay["delivery_authorized"]


def test_historical_decode_never_replays_timing_until_current_replay(monkeypatch):
    record, pin = captured_and_bound()
    raw = encode_local_trace_record(record,binding=pin,now=NOW)

    def fail(*args, **kwargs):
        pytest.fail("historical decode must not invoke the timing analyzer")

    from backend.investigator import local_timing_receipt
    monkeypatch.setattr(local_timing_receipt,"infer_request_origins",fail)
    assert decode_local_trace_record(raw,binding=pin) == record
    stale = replay_stored_local_timing_observation(raw,binding=pin,now=NOW+timedelta(seconds=301))
    assert stale["status"] == "ABSTAIN" and stale["timing_events"] == []
    assert stale["causal_certificate"] is None
    assert not stale["delivery_authorized"] and "observation" not in stale


def test_incomplete_capture_is_preserved_and_never_replayed_as_complete_timing():
    record, pin = captured_and_bound(incomplete=True)
    raw = encode_local_trace_record(record,binding=pin,now=NOW)
    back = decode_local_trace_record(raw,binding=pin)
    assert back == record
    projected = replay_stored_local_timing_observation(raw,binding=pin,now=NOW)
    assert projected["status"] == "INCOMPLETE_CAPTURE"
    assert projected["observation"]["payload"] == record.payload
    assert projected["unresolved_requests"][0]["reasons"] == ["MISSING_CHILD"]
    assert projected["timing_events"] == []


@pytest.mark.parametrize("field,value",[
    ("common_clock_id","another-clock"),("evidence_id","foreign"),("source_id","foreign"),
    ("target_service","foreign"),("target_version","v2"),("payload_sha256","0"*64),
    ("observed_at",NOW-timedelta(seconds=1)),("ingested_at",NOW+timedelta(seconds=1)),
    ("freshness_window_seconds",299),("redaction_count",1),
])
def test_independent_read_pin_cannot_be_replaced_by_stored_envelope(field,value):
    original,pin=captured_and_bound()
    raw=encode_local_trace_record(original,binding=pin,now=NOW)
    with pytest.raises(ValueError):
        decode_local_trace_record(raw,binding=replace(pin,**{field:value}))


def test_canonical_hash_recomputed_by_caller_does_not_match_independent_original_pin():
    original,pin=captured_and_bound()
    doc=json.loads(encode_local_trace_record(original,binding=pin,now=NOW))
    doc["observation"]["payload"]["spans"][0]["budget_ms"]=1
    payload=doc["observation"]["payload"]
    doc["observation"]["payload_sha256"]=sha256(canonical(payload)).hexdigest()
    with pytest.raises(ValueError):
        decode_local_trace_record(canonical(doc),binding=pin)


@pytest.mark.parametrize("change", ["noncanonical", "duplicate", "invalid_utf8", "nonfinite", "truncated",
                                     "unknown_envelope", "unknown_observation", "wrong_schema", "oversize"])
def test_invalid_storage_is_not_an_observation(change):
    original,pin=captured_and_bound()
    raw=encode_local_trace_record(original,binding=pin,now=NOW)
    doc=json.loads(raw)
    if change=="noncanonical":
        raw=b" " + raw
    elif change=="duplicate":
        raw=raw.replace(b'"schema":',b'"schema":"duplicate","schema":',1)
    elif change=="invalid_utf8":
        raw=b"\xff"+raw
    elif change=="nonfinite":
        raw=raw.replace(b'"redaction_count":0',b'"redaction_count":NaN',1)
    elif change=="truncated":
        raw=raw[:-1]
    elif change=="unknown_envelope":
        raw=canonical({**doc,"extra":True})
    elif change=="unknown_observation":
        doc["observation"]["extra"]=True
        raw=canonical(doc)
    elif change=="wrong_schema":
        raw=canonical({**doc,"schema":"unknown"})
    else:
        raw=b"x"*(MAX_LOCAL_TRACE_BYTES+1)
    with pytest.raises(ValueError):
        decode_local_trace_record(raw,binding=pin)


def test_stale_write_and_unrecognized_metadata_fail_closed():
    original,pin=captured_and_bound()
    for record,now in [(original,NOW+timedelta(seconds=301)),(replace(original,metadata={"unbound":"value"}),NOW)]:
        with pytest.raises(ValueError):
            encode_local_trace_record(record,binding=pin,now=now)


def test_nonzero_redaction_count_roundtrips_only_with_independent_exact_count():
    original,pin=captured_and_bound()
    original=replace(original,redaction_count=1)
    with pytest.raises(ValueError):
        encode_local_trace_record(original,binding=pin,now=NOW)
    pin=replace(pin,redaction_count=1)
    raw=encode_local_trace_record(original,binding=pin,now=NOW)
    assert decode_local_trace_record(raw,binding=pin).redaction_count == 1
    replay=replay_stored_local_timing_observation(raw,binding=pin,now=NOW)
    assert replay["observation"]["redaction_count"] == 1


def test_canonical_receipt_limit_never_expands_existing_normalized_payload_cap():
    from backend.investigator.evidence_model import MAX_PAYLOAD_BYTES

    original,pin=captured_and_bound()
    doc=json.loads(encode_local_trace_record(original,binding=pin,now=NOW))
    # Even a matching independent digest must not enlarge the existing 8 KiB
    # normalized evidence limit. The outer receipt still fits the 16 KiB cap.
    example=original.payload["spans"][0]
    rows=[{**example,"span_id":f"span-{i}","service":"local-service-"+"x"*70} for i in range(27)]
    payload={"spans":rows}
    payload_bytes=canonical(payload)
    assert len(payload_bytes)>MAX_PAYLOAD_BYTES
    digest=sha256(payload_bytes).hexdigest()
    doc["observation"]["payload"]=payload
    doc["observation"]["payload_sha256"]=digest
    malformed=replace(original,payload=payload,sha256=digest)
    pin=replace(pin,payload_sha256=digest)
    raw=canonical(doc)
    assert len(raw)<MAX_LOCAL_TRACE_BYTES
    assert not malformed.verify_integrity()
    with pytest.raises(ValueError):
        encode_local_trace_record(malformed,binding=pin,now=NOW)
    with pytest.raises(ValueError):
        decode_local_trace_record(raw,binding=pin)
