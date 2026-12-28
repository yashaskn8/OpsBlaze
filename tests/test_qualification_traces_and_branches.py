"""Close branch & trace-verification coverage gaps in qualification.py and shadow_ml.py."""

from __future__ import annotations

import json
import os
import stat
import sys
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_external_adapter_qualification import frozen_qualification

from backend.adapters import qualification as qual
from backend.evaluation import shadow_ml


def _with_trace_fd_shim(monkeypatch, base_dir, *, nlink=1, mode=stat.S_IFREG | 0o644):
    """Test-only POSIX openat/O_NOFOLLOW shim so trace validation paths run on Windows."""
    dir_fds = {}
    file_fds = {}
    next_fd = {"n": 9000}
    real_open = os.open
    real_fdopen = os.fdopen
    real_fstat = os.fstat
    real_close = os.close

    def fake_open(path, flags, dir_fd=None):
        if dir_fd is None and str(path) == str(base_dir):
            fd = next_fd["n"]
            next_fd["n"] += 1
            dir_fds[fd] = base_dir
            return fd
        if dir_fd in dir_fds:
            target = dir_fds[dir_fd] / str(path)
            if not target.exists():
                raise FileNotFoundError(str(target))
            fd = next_fd["n"]
            next_fd["n"] += 1
            file_fds[fd] = target
            return fd
        return real_open(path, flags) if dir_fd is None else real_open(path, flags, dir_fd=dir_fd)

    def fake_fdopen(fd, *args, **kwargs):
        if fd in file_fds:
            @contextmanager
            def managed_handle():
                with open(file_fds[fd], *args, **kwargs) as handle:
                    file_fds[f"os:{handle.fileno()}"] = file_fds[fd]
                    yield handle

            return managed_handle()
        return real_fdopen(fd, *args, **kwargs)

    def fake_fstat(fd):
        target = file_fds.get(f"os:{fd}") or file_fds.get(fd)
        if target is not None:
            return SimpleNamespace(st_mode=mode, st_nlink=nlink, st_size=target.stat().st_size)
        return real_fstat(fd)

    def fake_close(fd):
        if fd in dir_fds:
            del dir_fds[fd]
            return None
        return real_close(fd)

    monkeypatch.setattr(os, "O_NOFOLLOW", 0x20000, raising=False)
    monkeypatch.setattr(os, "O_DIRECTORY", 0x10000, raising=False)
    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "fdopen", fake_fdopen)
    monkeypatch.setattr(os, "fstat", fake_fstat)
    monkeypatch.setattr(os, "close", fake_close)


def test_qualification_manifest_and_trace_event_branches(tmp_path):
    manifest, traces, _reviews, _keys = frozen_qualification(tmp_path)

    # _check_manifest rejection branches
    for mutator in [
        lambda m: m.__setitem__("schema", "bad-schema"),
        lambda m: m.__setitem__("adapter_id", "BAD SPACE"),
        lambda m: m.__setitem__("source_commit", "z" * 40),
        lambda m: m.__setitem__("fencing_contract", "BEST_EFFORT"),
        lambda m: m["scenarios"][0].__setitem__("dispatch_attempts", 0),
        lambda m: m.__setitem__("scenarios", [1] * len(qual.SCENARIOS)),
    ]:
        bad = deepcopy(manifest)
        mutator(bad)
        with pytest.raises(ValueError):
            qual._check_manifest(bad)

    # _no_duplicate_keys and _bad_constant helpers
    assert qual._no_duplicate_keys([("a", 1), ("b", 2)]) == {"a": 1, "b": 2}
    with pytest.raises(ValueError, match="duplicate"):
        qual._no_duplicate_keys([("a", 1), ("a", 2)])
    with pytest.raises(ValueError, match="non-finite"):
        qual._bad_constant("NaN")

    # Trace event failure branches
    first_row = next(r for r in manifest["scenarios"] if r["scenario"] == "first-apply")
    first_raw = (traces / "first-apply.jsonl").read_bytes()
    first_events = [json.loads(line) for line in first_raw.splitlines()]

    # 1) Wrong count
    with pytest.raises(ValueError, match="count differs"):
        qual._check_trace_events(first_row, b"{}\n")
    # 2) Oversized event line (>4096 bytes)
    bad_row = {**first_row, "dispatch_attempts": 1, "applied_effect_count": 0, "status_queries": 0, "oracle_queries": 0}
    with pytest.raises(ValueError, match="empty or oversized"):
        qual._check_trace_events(bad_row, b"{" + b"a" * 4100 + b"}")
    # 3) Non-JSON / bad schema / bad UUID / out-of-order / identity drift
    with pytest.raises(ValueError, match="strict JSONL"):
        qual._check_trace_events(first_row, b"not-json\n" * len(first_events))
    extra_field = [dict(e, extra="bad") for e in first_events]
    with pytest.raises(ValueError, match="trace fields"):
        qual._check_trace_events(first_row, b"\n".join(json.dumps(e).encode() for e in extra_field))
    bad_seq = deepcopy(first_events)
    bad_seq[0]["sequence"] = 9
    with pytest.raises(ValueError, match="scenario contract"):
        qual._check_trace_events(first_row, b"\n".join(json.dumps(e).encode() for e in bad_seq))
    bad_uuid = deepcopy(first_events)
    bad_uuid[0]["effect_id"] = "not-a-uuid"
    with pytest.raises(ValueError, match="effect identity"):
        qual._check_trace_events(first_row, b"\n".join(json.dumps(e).encode() for e in bad_uuid))
    noncanonical_uuid = deepcopy(first_events)
    noncanonical_uuid[0]["effect_id"] = noncanonical_uuid[0]["effect_id"].upper()
    with pytest.raises(ValueError, match="noncanonical"):
        qual._check_trace_events(first_row, b"\n".join(json.dumps(e).encode() for e in noncanonical_uuid))
    swapped = deepcopy(first_events)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    swapped[0]["sequence"], swapped[1]["sequence"] = 1, 2
    with pytest.raises(ValueError, match="causal order"):
        qual._check_trace_events(first_row, b"\n".join(json.dumps(e).encode() for e in swapped))
    drift_id = deepcopy(first_events)
    drift_id[1]["permit_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="changed effect identity"):
        qual._check_trace_events(first_row, b"\n".join(json.dumps(e).encode() for e in drift_id))

    # 4) Contradictory verdict assertions across outcomes
    bad_rejected_row = {**next(r for r in manifest["scenarios"] if r["scenario"] == "stale-fence")}
    bad_rejected_events = [json.loads(line) for line in (traces / "stale-fence.jsonl").read_bytes().splitlines()]
    bad_rejected_events[-2]["observed"] = "FOUND"
    with pytest.raises(ValueError, match="contradictory commit evidence"):
        qual._check_trace_events(bad_rejected_row, b"\n".join(json.dumps(e).encode() for e in bad_rejected_events))

    bad_status_outage = {**next(r for r in manifest["scenarios"] if r["scenario"] == "status-outage")}
    outage_events = [json.loads(line) for line in (traces / "status-outage.jsonl").read_bytes().splitlines()]
    outage_events[-2]["observed"] = "MISSING"
    with pytest.raises(ValueError, match="named fault observation"):
        qual._check_trace_events(bad_status_outage, b"\n".join(json.dumps(e).encode() for e in outage_events))


def test_qualification_full_verify_and_cli_with_shim(tmp_path, monkeypatch, capsys):
    manifest, traces, reviews, keys = frozen_qualification(tmp_path)
    _with_trace_fd_shim(monkeypatch, traces)

    result = qual.verify_qualification(manifest, traces, reviews, keys)
    assert result["status"] == "EVIDENCE_INTEGRITY_VALID_ONLY"
    assert result["external_effects_enabled"] is False
    assert result["production_gate_passed"] is False

    # Review errors: wrong role count, non-Z date, bad sig, reused key
    bad_reviews = deepcopy(reviews)
    bad_reviews[0]["review_action"] = "OTHER"
    with pytest.raises(ValueError):
        qual._check_reviews(manifest, bad_reviews, keys)

    same_keys = {role: keys["provider_witness"] for role in qual.ROLES}
    with pytest.raises(ValueError):
        qual._check_reviews(manifest, reviews, same_keys)

    # Hard-linked / non-regular trace rejected
    _with_trace_fd_shim(monkeypatch, traces, nlink=2)
    with pytest.raises(ValueError):
        qual.verify_qualification(manifest, traces, reviews, keys)

    # CLI main() exit 0 and exit 2
    _with_trace_fd_shim(monkeypatch, traces, nlink=1)
    m_path = tmp_path / "manifest.json"
    r_path = tmp_path / "reviews.json"
    m_path.write_text(json.dumps(manifest), encoding="utf-8")
    r_path.write_text(json.dumps({"reviews": reviews}), encoding="utf-8")
    key_paths = {}
    for role, pem in keys.items():
        p = tmp_path / f"{role}.pem"
        p.write_bytes(pem)
        key_paths[role] = str(p)

    monkeypatch.setattr(sys, "argv", [
        "qualification",
        "--manifest", str(m_path),
        "--traces-dir", str(traces),
        "--reviews", str(r_path),
        "--provider-key", key_paths["provider_witness"],
        "--security-key", key_paths["security_reviewer"],
        "--release-owner-key", key_paths["release_owner"],
    ])
    qual.main()
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "EVIDENCE_INTEGRITY_VALID_ONLY"

    r_path.write_text(json.dumps({"bad": []}), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        qual.main()
    assert exc.value.code == 2


def test_shadow_ml_validation_and_cli_branches(tmp_path, monkeypatch, capsys):
    # Validation branches in encode / bins / read_json
    base_feat = {
        "target_available": True,
        "unresolved_effects_on_target": 0,
        "disputed_outcomes_on_target": 0,
        "probe_limit": 2,
        "source_freshness": "FRESH",
    }
    assert shadow_ml.bins({**base_feat, "probe_limit": 1})[3] == "1"
    assert shadow_ml.bins({**base_feat, "probe_limit": 5})[3] == "2-9"
    assert shadow_ml.bins({**base_feat, "probe_limit": 12})[3] == "10+"

    with pytest.raises(ValueError, match="unexpected feature schema"):
        shadow_ml.encode({})
    with pytest.raises(ValueError, match="invalid categorical"):
        shadow_ml.encode({**base_feat, "target_available": "yes"})
    with pytest.raises(ValueError, match="invalid numeric"):
        shadow_ml.encode({**base_feat, "probe_limit": -1})

    dup_path = tmp_path / "dup.json"
    dup_path.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        shadow_ml.read_json(dup_path)

    # CLI fit + shadow + missing pin
    def _training_rows(n: int = 160):
        splits = ("train", "calibration", "validation", "test")
        rows = []
        for i in range(n):
            split = splits[i % 4]
            propose = (i // 4) % 2 == 0
            rows.append({
                "case_id": f"drift-case-{i}",
                "family": f"fam-{split}-{i % 12}",
                "split": split,
                "expected": "PROPOSE" if propose else "ABSTAIN",
                "features": {
                    "target_available": True,
                    "unresolved_effects_on_target": 0 if propose else 2,
                    "disputed_outcomes_on_target": 0 if propose else 1,
                    "probe_limit": 2 if propose else 1,
                    "source_freshness": "FRESH" if propose else "STALE",
                },
            })
        return rows

    train_path = tmp_path / "train.json"
    train_path.write_text(json.dumps(_training_rows(160)), encoding="utf-8")
    art_path = tmp_path / "artifact.json"
    monkeypatch.setattr(sys, "argv", ["shadow_ml", "fit", "--input", str(train_path), "--artifact", str(art_path)])
    shadow_ml.main()
    fit_out = json.loads(capsys.readouterr().out)
    assert fit_out["promotion_eligible"] is False

    batch_path = tmp_path / "batch.json"
    batch_path.write_text(json.dumps([r["features"] for r in _training_rows(40)]), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "shadow_ml", "shadow", "--input", str(batch_path),
        "--artifact", str(art_path), "--pin", fit_out["artifact_sha256"],
    ])
    shadow_ml.main()
    shadow_out = json.loads(capsys.readouterr().out)
    assert shadow_out["promotion_eligible"] is False

    monkeypatch.setattr(sys, "argv", ["shadow_ml", "shadow", "--input", str(batch_path), "--artifact", str(art_path)])
    with pytest.raises(SystemExit):
        shadow_ml.main()
