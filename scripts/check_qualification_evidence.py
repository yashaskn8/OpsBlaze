"""Validate qualification gate definitions and numerical evidence consistency."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[1]

CANONICAL_GATES: dict[str, tuple[str, ...]] = {
    "G1": ("identity-provider", "governance"),
    "G2": ("external target adapter", "adapter"),
    "G3": ("multi-host", "restore"),
    "G4": ("held-out", "e5"),
    "G5": ("signed", "e6"),
    "G6": ("cross-cutting",),
    "P2-08": ("screen-reader", "accessibility"),
    "E4-07": ("held-out", "custody"),
}


def check_evidence_consistency(root: Path = ROOT) -> list[str]:
    """Return a list of consistency violations across authoritative and generated docs."""
    errors: list[str] = []

    gates_doc = (root / "docs/production-acceptance-gates.md").read_text(encoding="utf-8")
    constraints_doc = (root / "CONSTRAINTS.md").read_text(encoding="utf-8")
    matrix_doc = (root / "docs/engineering/repolens-integration/G1_G6_EVIDENCE_MATRIX.md").read_text(
        encoding="utf-8"
    )
    v1_matrix_doc = (root / "docs/engineering/V1_COMMUNITY_ACCEPTANCE_MATRIX.md").read_text(
        encoding="utf-8"
    )
    closure_doc = (root / "docs/engineering/G1_G6_CLOSURE_AND_HANDOFF.md").read_text(
        encoding="utf-8"
    )
    report_doc = (root / "docs/engineering/repolens-integration/QUALIFICATION_REPORT.md").read_text(
        encoding="utf-8"
    )
    eval_results = json.loads(
        (root / "docs/engineering/repolens-integration/evaluation_results.json").read_text(
            encoding="utf-8"
        )
    )
    bench_results = json.loads(
        (root / "docs/engineering/repolens-integration/overhead_benchmark.json").read_text(
            encoding="utf-8"
        )
    )

    script_dir = ScriptDirectory.from_config(Config(str(root / "alembic.ini")))
    alembic_head = script_dir.get_current_head()
    migration_count = len(list(script_dir.walk_revisions()))
    if alembic_head and alembic_head not in constraints_doc:
        errors.append(f"CONSTRAINTS.md does not cite current Alembic head {alembic_head!r}")
    if alembic_head and alembic_head not in v1_matrix_doc:
        errors.append(
            f"V1_COMMUNITY_ACCEPTANCE_MATRIX.md does not cite current Alembic head {alembic_head!r}"
        )
    if f"`{migration_count}`" not in v1_matrix_doc:
        errors.append(
            f"V1_COMMUNITY_ACCEPTANCE_MATRIX.md does not cite current migration count `{migration_count}`"
        )
    if "formally accepted" in v1_matrix_doc.lower():
        errors.append("V1_COMMUNITY_ACCEPTANCE_MATRIX.md must not claim formal acceptance")
    if "gates remain **`blocked`**" not in v1_matrix_doc.lower() and "gates remain **blocked**" not in v1_matrix_doc.lower():
        errors.append("V1_COMMUNITY_ACCEPTANCE_MATRIX.md must keep external G1-G6 gates BLOCKED")

    for gate in ("G1", "G2", "G3", "G4 / E4-07", "G5", "G6"):
        matching = [
            ln for ln in closure_doc.splitlines()
            if ln.strip().startswith("|") and f"**{gate}**" in ln
        ]
        if not matching or "| **`BLOCKED`** |" not in matching[0]:
            errors.append(f"G1_G6_CLOSURE_AND_HANDOFF.md must keep {gate} BLOCKED")
    p208_rows = [
        ln for ln in closure_doc.splitlines()
        if ln.strip().startswith("|") and "**P2-08**" in ln
    ]
    if not p208_rows or "| **`MANUAL PENDING`** |" not in p208_rows[0]:
        errors.append("G1_G6_CLOSURE_AND_HANDOFF.md must keep P2-08 MANUAL PENDING")

    for line_marker in (
        "## G1 — Identity-provider integration and governance: BLOCKED",
        "## G2 — External target adapter qualification: BLOCKED",
        "## G3 — Multi-host recovery, restore and operational reliability: BLOCKED",
        "## G4 — Protected independent held-out E5 evaluation: BLOCKED",
        "## G5 — Signed human-controlled E6 release: BLOCKED",
        "## G6 — Cross-cutting production release: BLOCKED",
    ):
        if line_marker not in gates_doc:
            errors.append(f"Missing canonical blocked header in production-acceptance-gates.md: {line_marker}")

    matrix_lower = matrix_doc.lower()
    for gate, required_terms in CANONICAL_GATES.items():
        if gate in {"G4", "E4-07"}:
            matching_lines = [
                ln.lower()
                for ln in matrix_doc.splitlines()
                if ln.strip().startswith("|") and gate.lower() in ln.lower().split("|")[1]
            ]
        else:
            matching_lines = [
                ln.lower()
                for ln in matrix_doc.splitlines()
                if ln.strip().startswith("|") and f"**{gate.lower()}**" in ln.lower()
            ]
        if not matching_lines:
            errors.append(f"Missing row for {gate} in G1_G6_EVIDENCE_MATRIX.md")
            continue
        row = matching_lines[0]
        for term in required_terms:
            if term not in row:
                errors.append(f"Gate row {gate} missing canonical keyword {term!r} in G1_G6_EVIDENCE_MATRIX.md")
        if "| **`blocked`** |" not in row and "| **`manual pending`** (`blocked`) |" not in row:
            errors.append(f"Gate row {gate} must remain BLOCKED locally in G1_G6_EVIDENCE_MATRIX.md")

    if "formally accepted" in matrix_lower:
        errors.append("G1_G6_EVIDENCE_MATRIX.md must not claim any gate is FORMALLY ACCEPTED")

    # Numerical reconciliation: evaluation_results.json vs QUALIFICATION_REPORT.md
    baseline_mrr = eval_results["rca_comparison_on_identical_frozen_inputs"]["sustained_shift_baseline"]["mrr"]
    if f"`{baseline_mrr:.4f}`" not in report_doc:
        errors.append(
            f"QUALIFICATION_REPORT.md missing exact baseline MRR `{baseline_mrr:.4f}` from evaluation_results.json"
        )
    if "0.8333" in report_doc:
        errors.append("QUALIFICATION_REPORT.md still contains stale MRR 0.8333")
    if "synthetic_deterministic" not in report_doc:
        errors.append("QUALIFICATION_REPORT.md must classify the 16-scenario suite as synthetic_deterministic")

    # Numerical reconciliation: overhead_benchmark.json math
    dis = bench_results["repolens_http_overhead"]["observability_disabled"]["latency_ms_p50"]
    en = bench_results["repolens_http_overhead"]["observability_enabled"]["latency_ms_p50"]
    expected_delta = round(en - dis, 3)
    if abs(bench_results["p50_latency_overhead_ms"] - expected_delta) > 1e-3:
        errors.append(f"overhead_benchmark.json p50 delta mismatch: {bench_results['p50_latency_overhead_ms']} != {expected_delta}")

    # OMEGA VI cross-artifact gate registry & anti-placeholder integrity checks
    reg_path = root / "docs/engineering/TITAN_RELEASE_GATE_REGISTRY.json"
    if reg_path.is_file():
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        allowed = set(reg.get("allowed_dispositions") or [])
        t_gates = reg.get("titan_gates_g01_g15") or []
        e_gates = reg.get("enterprise_gates_g1_g6") or []
        if [g.get("gate_id") for g in t_gates] != [f"G{i:02d}" for i in range(1, 16)]:
            errors.append("TITAN_RELEASE_GATE_REGISTRY.json must define exact G01-G15 namespace")
        if [g.get("gate_id") for g in e_gates] != [f"G{i}" for i in range(1, 7)]:
            errors.append("TITAN_RELEASE_GATE_REGISTRY.json must define exact G1-G6 namespace")
        for g in [*t_gates, *e_gates]:
            if g.get("disposition") not in allowed:
                errors.append(f"Invalid disposition for {g.get('gate_id')} in TITAN_RELEASE_GATE_REGISTRY.json")
            if g.get("disposition") == "INDEPENDENTLY_ACCEPTED" and not reg.get("promotion_eligible"):
                errors.append(f"Gate {g.get('gate_id')} cannot be INDEPENDENTLY_ACCEPTED while promotion_eligible=false")

    sec_qual_path = root / "docs/engineering/TITAN_SECURITY_INTELLIGENCE_QUALIFICATION.json"
    if sec_qual_path.is_file():
        sq = json.loads(sec_qual_path.read_text(encoding="utf-8"))
        refs = sq.get("recorded_public_benchmarks_reference") or {}
        if refs.get("loghub_bgl_macro_f1") is None or refs.get("nab_real_macro_f1") is None:
            errors.append("TITAN_SECURITY_INTELLIGENCE_QUALIFICATION.json has null public benchmark references")
        suite = sq.get("modern_2026_defensive_suite_120_cases") or {}
        if "binary_f1" not in suite or "macro_f1" not in suite:
            errors.append("TITAN_SECURITY_INTELLIGENCE_QUALIFICATION.json must report both binary_f1 and macro_f1")

    perf_path = root / "docs/engineering/TITAN_SUSTAINED_PERFORMANCE.json"
    if perf_path.is_file():
        pf = json.loads(perf_path.read_text(encoding="utf-8"))
        res = pf.get("resources") or {}
        for k in ("process_rss_before_mib", "process_rss_after_mib"):
            val = res.get(k)
            if val is not None and float(val) <= 0.0:
                errors.append(f"TITAN_SUSTAINED_PERFORMANCE.json masks unavailable {k} as {val}")

    return errors


def main() -> int:
    violations = check_evidence_consistency()
    if violations:
        for item in violations:
            print(f"EVIDENCE_CONSISTENCY_ERROR: {item}", file=sys.stderr)
        return 1
    print("Checked qualification gate alignment and numerical reconciliation: 0 contradictions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
