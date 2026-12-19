import json

from backend.evaluation.rca_network_counters import network_evidence, project_counters


def test_projection_keeps_only_paired_counters_for_known_services():
    header = (
        "time,shop_container_network_receive_packets_total,"
        "shop_container_network_receive_packets_dropped_total,"
        "shop_container_network_transmit_packets_dropped_total,"
        "other_container_network_receive_packets_total,"
        "other_container_network_receive_packets_dropped_total,note\n"
    )
    raw = (header + "123,900,3,5,100,8,private metadata\n").encode()
    projected = project_counters(raw, ["shop"], 120, 140)
    assert projected["pairs"] == [
        {"service": "shop", "direction": "receive", "samples": [[123, 900, 3]]}
    ]
    assert "private" not in json.dumps(projected)


def test_counter_evidence_rejects_resets_traffic_only_and_unscraped_interval():
    samples = [
        [0, 0, 0], [1, 100, 1], [2, 200, 2], [3, 300, 3],
        [4, 500, 5], [5, 700, 7], [6, 900, 9],
        [7, 0, 0], [8, 200, 2], [100, 500, 50],
    ]
    def run(rows):
        return network_evidence(
            {"pairs": [{"service": "shop", "direction": "receive", "samples": rows}]},
            ["shop"], onset=4, start=0, end=105,
        )

    assert run(samples) == (1, set())
    needed = [row[:] for row in samples]
    needed[5][2] = 20
    needed[6][2] = 35
    assert run(needed) == (1, {"shop"})


def test_counter_evidence_requires_positive_drop_changes_in_more_than_one_interval():
    rows = [[i, 100 * i, 100 if i >= 7 else 0] for i in range(12)]
    assert network_evidence(
        {"pairs": [{"service": "shop", "direction": "transmit", "samples": rows}]},
        ["shop"], onset=5, start=0, end=12,
    ) == (1, set())


def test_counter_sidecar_is_fingerprinted_in_both_arms(tmp_path):
    import hashlib

    from backend.evaluation.rcaeval_blind import run

    cid = "fixture-0001"
    case = tmp_path / "cases" / cid
    case.mkdir(parents=True)
    manifest = json.dumps({"schema_version": 1, "dataset": "fixture", "n_cases": 1, "case_ids": [cid]}).encode()
    (tmp_path / "manifest.json").write_bytes(manifest)
    (case / "task.json").write_text(json.dumps({
        "schema_version": 1, "case_id": cid, "dataset": "fixture",
        "standard_window": {"start": 0, "end": 11}, "inject_time": 5,
        "candidate_services": ["shop"], "candidate_indicators": ["shop_latency"],
        "files": {"metrics": "metrics.csv", "network_counters": "network_counters.json"},
    }))
    (case / "metrics.csv").write_text("time,shop_latency\n" + "".join(
        f"{i},{100 if i < 5 else 200}\n" for i in range(12)
    ))
    view = json.dumps({"pairs": [{"service": "shop", "direction": "receive",
                                  "samples": [[i, i * 100, max(i - 5, 0) * 20] for i in range(12)]}]}).encode()
    (case / "network_counters.json").write_bytes(view)
    for enabled in (False, True):
        output = tmp_path / str(enabled)
        run(tmp_path, output, hashlib.sha256(manifest).hexdigest(), {
            "strategy": "sustained_shift", "window_mode": "standard", "window": 5, "horizon": 6,
            "persistence": 2, "threshold": 3.5, "relative_floor": 0.05, "floor": 0.000001,
            "respect_sample_gaps": True, "packet_counters": enabled,
        })
        row = json.loads(output.read_text())
        evidence = json.loads(row["reasoning"])
        assert evidence["network_counters_sha256"] == hashlib.sha256(view).hexdigest()
        assert row["ranks"] == ["shop_latency"]
        assert evidence.get("counter_supported_services") == (1 if enabled else None)


def test_projection_requires_exact_integer_counters_and_timestamps():
    raw = (
        b"time,shop_network_receive_packets_total,shop_network_receive_packets_dropped_total\n"
        b"120.00000000000000000001,900,3\n"
        b"121,4503599627370495.9,3\n"
        b"122,900,2.9999999999999999\n"
        b"123.0,9.01e2,3.0\n"
        b"124,9_000,4\n"
        b"125,9e999999999999999999999,4\n"
        b"126,9007199254740991,4\n"
        b"127,9007199254740992,4\n"
    )
    assert project_counters(raw, ["shop"], 120, 140)["pairs"] == [
        {"service": "shop", "direction": "receive", "samples": [[123, 901, 3], [126, 9007199254740991, 4]]}
    ]
