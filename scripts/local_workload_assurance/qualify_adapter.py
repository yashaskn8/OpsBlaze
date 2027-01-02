"""Qualification of reusable in-scope adapter without exposing hidden labels to inference."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from bench_env import output_dir
from trace_adapter import FixtureTopology, matched_native_rank, qualify

OUT = output_dir()
ROOT = "gateway"
CHILDREN = ("pandas-groupby", "scipy-solver")


def topology(layout):
    return FixtureTopology(ROOT, CHILDREN, layout)


def evaluate(rows, layout):
    reports = []
    baseline = None
    for row in rows:
        records = row["records"] if layout == "parallel" else row["request_records"]
        expected = row["n"] if layout == "parallel" else row["requests"]
        r = qualify(
            records,
            expected_calls=expected,
            topology=topology(layout),
            trusted_local_fixture=True,
        )
        if baseline is None:
            baseline = r
        native = matched_native_rank(baseline, r)
        # Only used in scoring after inference.
        roots = set(row["phase"]["roots"])
        rank = r["proposed_investigation_sites"]
        n_rank = [v[0] for v in native["ranked"]]
        reports.append(
            {
                "case": row["phase"]["id"],
                "layout": layout,
                "roots": sorted(roots),
                "adapter": {k: v for k, v in r.items() if k != "native_span_summary"},
                "native_ranking": native,
                "outside_metric_visibility": row["phase"].get("omit", []),
                "adapter_exact": r["status"] == "OBSERVED_CANDIDATE_SITES"
                and set(rank) == roots,
                "native_origin_top1": (bool(n_rank) and n_rank[0] in roots)
                if roots
                else None,
                "adapter_origin_top1": (bool(rank) and rank[0] in roots)
                if roots
                else None,
                "native_clean_nonranking": not bool(n_rank) if not roots else None,
            }
        )
    return reports


parallel = json.loads((OUT / "parallel-results.json").read_text())
serial_file = OUT / "serial-timed/results.json"
serial = json.loads(serial_file.read_text()) if serial_file.exists() else []
reports = evaluate(parallel, "parallel") + evaluate(serial, "serial")
cases = [r for r in reports if r["roots"]]
clean = [r for r in reports if not r["roots"]]
valid = parallel[0]["records"]
n = len(valid)


def mutate(root, path, value):
    r = deepcopy(root)
    target = r
    for k in path[:-1]:
        target = target[k]
    target[path[-1]] = value
    return r


options = {
    "expected_calls": n,
    "topology": topology("parallel"),
    "trusted_local_fixture": True,
}
guards = [
    ("missing_request", valid[:-1], options),
    (
        "missing_child",
        mutate(valid, [0, "body", "children"], valid[0]["body"]["children"][:-1]),
        options,
    ),
    (
        "duplicate_child",
        mutate(valid, [0, "body", "children", 1], valid[0]["body"]["children"][0]),
        options,
    ),
    (
        "invalid_negative_end",
        mutate(valid, [0, "body", "children", 0, "span_end_ns"], -1),
        options,
    ),
    (
        "child_outside_parent",
        mutate(
            valid,
            [0, "body", "children", 0, "span_start_ns"],
            valid[0]["span_start_ns"] - 1,
        ),
        options,
    ),
    ("unknown_clock", valid, {**options, "clock_scope": "foreign-clock"}),
    ("untrusted", valid, {**options, "trusted_local_fixture": False}),
    ("no_expected_topology", valid, {**options, "topology": None}),
    ("inconsistent_status", mutate(valid, [0, "status"], 502), options),
    ("duplicate_root_request", mutate(valid, [1], valid[0]), options),
    ("overlap_serial_contract", valid, {**options, "topology": topology("serial")}),
    ("inconsistent_duration", mutate(valid, [0, "elapsed_ms"], 10**8), options),
    (
        "malformed_number",
        mutate(valid, [0, "body", "children", 0, "status"], True),
        options,
    ),
    ("invalid_admission_population", valid, {**options, "expected_calls": 10000}),
]
denials = []
for label, records, kwargs in guards:
    r = qualify(records, **kwargs)
    assert (
        r["status"] == "ABSTAIN"
        and not r["proposed_investigation_sites"]
        and not r["causal_certifications"]
    ), (label, r)
    denials.append({"case": label, "status": r["status"], "reason": r["reason"]})
summary = {
    "evaluated": len(reports),
    "serial_cases": len(serial),
    "parallel_cases": len(parallel),
    "adapter_exact": sum(r["adapter_exact"] for r in reports),
    "fault_cases": len(cases),
    "adapter_fault_top1": sum(r["adapter_origin_top1"] for r in cases),
    "native_fault_top1": sum(r["native_origin_top1"] for r in cases),
    "clean_controls": len(clean),
    "native_clean_nonranking": sum(r["native_clean_nonranking"] for r in clean),
    "adapter_clean_exact": sum(r["adapter_exact"] for r in clean),
    "guard_abstentions": len(denials),
    "certifications": sum(len(r["adapter"]["causal_certifications"]) for r in reports),
    "limitations": "Same additional trusted fixture spans for native ranking and adapter. Native ranking does not produce an exact root set; only top-one hit compared. Threshold candidate set is scoped to owner-controlled known topology and instrumented symptoms, not proof of causality. Labels used only for scoring.",
}
receipt = {
    "adapter_sha256": hashlib.sha256(
        (Path(__file__).parent / "trace_adapter.py").read_bytes()
    ).hexdigest(),
    "qualifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    "summary": summary,
    "reports": reports,
    "guards": denials,
}
(OUT / "adapter-qualification.json").write_text(
    json.dumps(receipt, indent=2, allow_nan=False)
)
print(json.dumps(summary, indent=2))
for r in reports:
    print(
        r["case"],
        r["adapter"]["status"],
        r["adapter"]["proposed_investigation_sites"],
        r["roots"],
        r["native_ranking"],
    )
