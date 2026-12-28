"""Offline only; no publisher contact or unfreezing of existing grades."""

import urllib.request

import pytest

from scripts import genesis2_ops_lite_truth as custody

ORIGIN = (
    "https://huggingface.co/datasets/anon-ops/ops-lite/resolve/"
    + custody.REV
    + "/cases/case-123/label.json"
)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://huggingface.co/" + custody.REV,
        "https://example.invalid/label.json",
        "https://huggingface.co/datasets/other/resolve/main/label.json",
        ORIGIN + "?other=x",
        "https://huggingface.co/datasets/anon-ops/ops-lite/resolve/"
        + custody.REV
        + "/cases/../label.json",
    ],
)
def test_invalid_initial_origin_or_path_never_opens(monkeypatch, url):
    def never(*args, **kwargs):
        raise AssertionError("unexpected external request")

    monkeypatch.setattr(urllib.request, "urlopen", never)
    with pytest.raises(ValueError):
        custody.read(url, 8)


@pytest.mark.parametrize("limit", [True, 0, -1, 64 * 1024 + 1, 1.5])
def test_label_envelope_checked_before_any_open(monkeypatch, limit):
    def never(*args, **kwargs):
        raise AssertionError("unexpected external request")

    monkeypatch.setattr(urllib.request, "urlopen", never)
    with pytest.raises(ValueError):
        custody.read(ORIGIN, limit)


def test_valid_pinned_source_uses_bounded_shared_https_client(monkeypatch):
    calls = []

    def fake(url, **kwargs):
        calls.append((url, kwargs))
        return b"label"

    monkeypatch.setattr(custody, "read_source", fake)
    assert custody.read(ORIGIN, 512) == b"label"
    assert calls == [
        (ORIGIN, {"agent": "OpsBlazeResearch/1.0", "timeout": 30, "limit": 512})
    ]


def test_label_schema_and_duplicate_fields_rejected():
    entry = {"path": "cases/x/label.json", "size": 10, "oid": "a" * 40, "type": "file"}
    assert custody.label_entry([entry], "cases/x/") == entry
    with pytest.raises(ValueError, match="repeated"):
        custody.label_entry([entry, entry], "cases/x/")
    with pytest.raises(ValueError, match="metadata"):
        custody.label_entry([{**entry, "size": 1 << 40}], "cases/x/")
    with pytest.raises(ValueError, match="duplicate"):
        custody.decode_label(
            b'{"faults":[],"faults":[],"service_edges":[],"process_applicable":false}'
        )
    with pytest.raises(ValueError, match="fault schema"):
        custody.decode_label(
            b'{"faults":[{"service":"s","chaos_type":"x","role":"fiction"}],"service_edges":[],"process_applicable":false}'
        )
