"""Report the OpsBlaze Omega inventory and its historical blueprint traceability."""

import argparse
import json
import re
import subprocess
import sys
import tarfile
from collections import Counter
from hashlib import file_digest
from pathlib import Path, PurePosixPath

COMMUNITY_GATES = ("C1", "C2", "C3", "C4", "C5", "C6")
ENTERPRISE_GATES = frozenset(f"G{i}" for i in range(1, 7))
PROFILES = ("community", "enterprise")
APPLICABILITY = {"MANDATORY", "CONDITIONAL", "RECOMMENDED", "NOT_APPLICABLE"}
VERIFICATION_STATES = {
    "NOT_ASSESSED", "NOT_IMPLEMENTED", "PARTIALLY_IMPLEMENTED", "IMPLEMENTED_UNVERIFIED",
    "LOCALLY_VERIFIED", "CI_VERIFIED", "ACCEPTANCE_PENDING", "BLOCKED_EXTERNAL_DEPENDENCY",
    "INCONCLUSIVE", "FAILED", "NOT_APPLICABLE", "ACCEPTED_FOR_DECLARED_SCOPE",
}
OMEGA_EXCLUSIONS = {"SH-REL-01": "USER_AUTHORIZED_SCOPE_EXCLUSION"}
IMPORTED_STATES = VERIFICATION_STATES - {"ACCEPTED_FOR_DECLARED_SCOPE"}
VERIFICATION_PRECEDENCE = (
    "FAILED", "BLOCKED_EXTERNAL_DEPENDENCY", "NOT_IMPLEMENTED", "NOT_ASSESSED",
    "PARTIALLY_IMPLEMENTED", "INCONCLUSIVE", "ACCEPTANCE_PENDING", "IMPLEMENTED_UNVERIFIED",
    "LOCALLY_VERIFIED", "CI_VERIFIED",
)
FULL_SHA = re.compile(r"[0-9a-f]{40}")


def evidence_freshness(
    repository: Path, verified_commit: str, target_commit: str | None, covered_paths: list[str],
) -> str:
    """Distinguish proven changed history from unavailable source evidence."""
    if not FULL_SHA.fullmatch(verified_commit) or (target_commit and not FULL_SHA.fullmatch(target_commit)):
        raise ValueError("evidence requires full source commits")
    if not covered_paths or any(
        not path or path == "." or "\\" in path or PurePosixPath(path).is_absolute()
        or ".." in PurePosixPath(path).parts
        for path in covered_paths
    ):
        raise ValueError("evidence requires literal repository-relative covered paths")
    if target_commit is None:
        return "NOT_EVALUATED"
    try:
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", verified_commit, target_commit],
            cwd=repository, capture_output=True, check=False,
        )
        # Git's exit status 1 means not an ancestor in the available graph.
        # Other nonzero statuses mean the comparison could not be performed.
        if ancestry.returncode not in (0, 1):
            return "NOT_EVALUATED"
        if ancestry.returncode == 0:
            changes = subprocess.run(
                ["git", "--literal-pathspecs", "log", "--full-history", "-1", "--format=%H",
                 f"{verified_commit}..{target_commit}", "--", *covered_paths],
                cwd=repository, capture_output=True, check=False,
            )
            if changes.returncode:
                return "NOT_EVALUATED"
            if changes.stdout:
                return "STALE"
            if verified_commit == target_commit:
                return "FRESH"
        # A shallow boundary can hide either ancestry or a changed path. Only
        # complete history supports an inference from no matching commits.
        shallow = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=repository, capture_output=True, check=False,
        )
        if shallow.returncode or shallow.stdout.strip() != b"false":
            return "NOT_EVALUATED"
        return "STALE" if ancestry.returncode == 1 else "FRESH"
    except OSError:
        return "NOT_EVALUATED"


def apply_engineering_evidence(
    omega: dict, evidence: dict, repository: Path, target_commit: str | None,
) -> None:
    rows = {row["id"]: row for row in omega["requirements"]}
    freshness = Counter()
    for row_id, record in evidence.items():
        if (
            row_id not in rows or row_id in omega["exclusions"]
            or record["profile"] not in PROFILES
            or rows[row_id]["applicability"][record["profile"]] == "NOT_APPLICABLE"
            or record["verification"] not in {"PARTIALLY_IMPLEMENTED", "LOCALLY_VERIFIED", "CI_VERIFIED"}
            or not record["evidence"] or not record["environment"]
        ):
            raise ValueError(f"invalid engineering evidence for {row_id}")
        status = evidence_freshness(repository, record["commit"], target_commit, record["covered_paths"])
        rows[row_id]["engineering_evidence"] = {**record, "freshness": status}
        if status == "FRESH":
            rows[row_id]["current_verification"] = {record["profile"]: record["verification"]}
        else:
            rows[row_id].pop("current_verification", None)
        freshness[status] += 1
    omega["engineering_evidence_status"] = dict(freshness)


def omega_requirements(path: Path, anchor_ids: set[str], capability_ids: set[str]) -> dict:
    ledger = json.loads(path.read_text(encoding="utf-8"))
    if ledger["schema"] != "titan20-omega-ledger/1" or ledger["project"] != "OpsBlaze":
        raise ValueError("unsupported OpsBlaze Omega ledger")
    rows = ledger["requirements"]
    by_id = {row["id"]: row for row in rows}
    anchors = ledger["traceability"]
    children = [child for group in anchors.values() for child in group]
    original_ids = {row["id"] for row in rows if row["origin"] == "ORIGINAL"}
    if (
        len(by_id) != len(rows)
        or anchors.keys() != anchor_ids
        or any(not group for group in anchors.values())
        or len(children) != len(original_ids)
        or set(children) != original_ids
    ):
        raise ValueError("Omega rows must preserve unique IDs and cover each original anchor")
    for anchor_id, group in anchors.items():
        expected_parent = f"OB-{anchor_id}" if len(group) > 1 else None
        for child in group:
            if by_id[child]["original_id"] != anchor_id or by_id[child]["parent_id"] != expected_parent:
                raise ValueError(f"Omega traceability mismatch for {child}")
    exclusions = ledger["exclusions"]
    manual = ledger["manual_acceptance"]
    if exclusions != OMEGA_EXCLUSIONS or not (exclusions.keys() | manual.keys()) <= by_id.keys():
        raise ValueError("Omega ledger contains an unrecognized scope exclusion or manual requirement")
    for row in rows:
        row_id = row["id"]
        dependencies = set(row["dependencies"])
        applicability = row["applicability"]
        status = row["profile_status"]
        per_project = row["status"] == "PER_PROJECT"
        expected_status_keys = {"OpsBlaze"} if per_project else set(PROFILES)
        if (
            row["project"] != "OpsBlaze"
            or not row["acceptance_criterion"]
            or not row["evidence_required"]["positive"]
            or not row["evidence_required"]["negative"]
            or not dependencies <= capability_ids | ENTERPRISE_GATES
            or applicability.keys() != set(PROFILES)
            or not set(applicability.values()) <= APPLICABILITY
            or status.keys() != expected_status_keys
            or not set(status.values()) <= IMPORTED_STATES
            or (not per_project and row["status"] not in IMPORTED_STATES)
        ):
            raise ValueError(f"invalid Omega applicability, evidence, status or dependency for {row_id}")
        community = status["OpsBlaze"] if per_project else status["community"]
        enterprise = status.get("enterprise", "NOT_ASSESSED")
        if applicability["community"] == "NOT_APPLICABLE":
            if community == "BLOCKED_EXTERNAL_DEPENDENCY":
                enterprise = community
            community = "NOT_APPLICABLE"
        elif row_id in manual:
            community = "ACCEPTANCE_PENDING"
        row["verification"] = {"community": community, "enterprise": enterprise}
        row["profile_dependencies"] = {
            "community": [
                dep for dep in row["dependencies"]
                if dep in capability_ids and applicability["community"] != "NOT_APPLICABLE"
            ],
            "enterprise": row["dependencies"],
        }

    in_scope = [row for row in rows if row["id"] not in exclusions]
    verification = {
        profile: Counter(row["verification"][profile] for row in in_scope)
        for profile in PROFILES
    }
    return {
        "source": ledger["source"],
        "total": len(rows),
        "origins": dict(Counter(row["origin"] for row in rows)),
        "original_anchors": anchors,
        "exclusions": exclusions,
        "manual_acceptance": manual,
        **{
            profile: {
                "applicability": dict(Counter(row["applicability"][profile] for row in in_scope)),
                "verification": dict(verification[profile]),
                "accepted": verification[profile]["ACCEPTED_FOR_DECLARED_SCOPE"],
            }
            for profile in PROFILES
        },
        "requirements": rows,
    }


def release_requirements(docs: Path, source_commit: str | None = None) -> dict:
    audit = json.loads((docs / "requirements-audit.json").read_text(encoding="utf-8"))
    ledger = json.loads((docs / "requirements-ledger.json").read_text(encoding="utf-8"))
    profiles = ledger["release_profiles"]
    predicates = profiles["enterprise"]["gate_predicates"]
    if set(predicates) != ENTERPRISE_GATES or any(
        not isinstance(items, list) or not items or not all(isinstance(item, str) and item.strip() for item in items)
        for items in predicates.values()
    ):
        raise ValueError("every Enterprise gate requires explicit evidence predicates")
    community_config = profiles["community"]
    outside = community_config["outside_local_scope"]
    accepted = community_config["accepted_evidence"]
    gates = community_config["gate_evidence"]
    capability_gates = {row["id"]: row["production_gates"] for row in ledger["requirements"]}
    anchor_ids = {row["id"] for capability in audit["capabilities"] for row in capability["requirements"]}
    omega = omega_requirements(docs / ledger["omega_atomic_ledger"], anchor_ids, set(capability_gates))
    apply_engineering_evidence(omega, ledger["omega_engineering_evidence"], docs.resolve().parent, source_commit)
    in_scope = [row for row in omega["requirements"] if row["id"] not in omega["exclusions"]]
    omega["candidate_evidence_counts"] = dict(Counter(
        row.get("engineering_evidence", {}).get("freshness", "HISTORICAL_ONLY") for row in in_scope
    ))
    for profile in PROFILES:
        omega[profile]["verification"] = dict(Counter(
            row.get("current_verification", {}).get(profile, row["verification"][profile])
            for row in in_scope
        ))
    atomic_status = {
        row["id"]: row.get("current_verification", {}).get("community", row["verification"]["community"])
        for row in in_scope
    }
    rows = []
    for capability in audit["capabilities"]:
        for row in capability["requirements"]:
            item_id = row["id"]
            historical = row["status"]
            local_implementation = row.get("local_implementation", "")
            if historical == "VERIFIED WORKING" or local_implementation.startswith("COMPLETE_"):
                implementation = "IMPLEMENTED"
            else:
                implementation = "PARTIALLY_IMPLEMENTED"
            child_status = {atomic_status[child] for child in omega["original_anchors"][item_id]}
            verification = next(
                (state for state in VERIFICATION_PRECEDENCE if state in child_status),
                "NOT_APPLICABLE",
            )

            community_status = verification if implementation == "IMPLEMENTED" else implementation
            if historical == "PARTIALLY IMPLEMENTED":
                community_status = "PARTIALLY_IMPLEMENTED"
            if item_id in outside:
                community_status = "NOT_APPLICABLE_TO_COMMUNITY"
            elif item_id in accepted:
                community_status = "COMMUNITY_ACCEPTED"

            rows.append({
                "id": item_id,
                "blueprint_section": capability["section"],
                "blueprint_pages": capability["pdf_pages"],
                "requirement": row["requirement"],
                "historical_status": historical,
                "engineering_status": implementation,
                "runtime_verification": verification,
                "implementation": row["implementation"],
                "consumers": row["consumers"],
                "tests": row["tests"],
                "evidence": row["evidence"],
                "dependencies": row["dependencies"],
                "remaining": row["remaining"],
                "community": {
                    "applicable": item_id not in outside,
                    "status": community_status,
                    "reason": outside.get(item_id, ""),
                    "acceptance_evidence": accepted.get(item_id),
                },
                "enterprise": {
                    "applicable": True,
                    "status": "ENTERPRISE_BLOCKED",
                    "gates": row.get("external_acceptance", {}).get("gates") or capability_gates[capability["capability"]],
                },
            })

    row_ids = {row["id"] for row in rows}
    if len(row_ids) != len(rows) or not (outside.keys() | accepted.keys()) <= row_ids or outside.keys() & accepted.keys():
        raise ValueError("profile applicability or acceptance refers to inconsistent requirement IDs")
    if not gates.keys() <= set(COMMUNITY_GATES) or any(
        not isinstance(evidence, str) or not evidence.strip()
        for evidence in (*accepted.values(), *gates.values())
    ):
        raise ValueError("each Community acceptance needs explicit evidence against a known requirement or gate")
    historical_counts = Counter(row["historical_status"] for row in rows)
    if dict(historical_counts) != audit["status_counts"]:
        raise ValueError("historical audit totals disagree with the atomic requirements")
    counts = Counter(row["community"]["status"] for row in rows)
    applicable = sum(row["community"]["applicable"] for row in rows)
    pending = applicable - counts["COMMUNITY_ACCEPTED"]
    omega_community = omega["community"]
    qualified = (
        pending == 0
        and gates.keys() == set(COMMUNITY_GATES)
        and omega_community["accepted"] == omega_community["applicability"]["MANDATORY"]
    )
    return {
        "architecture_version": profiles["architecture_version"],
        "source_commit": source_commit,
        "evidence_baseline": profiles["evidence_baseline"],
        "omega": omega,
        "historical_status_counts": dict(historical_counts),
        "community": {
            "applicable": applicable,
            "accepted": counts["COMMUNITY_ACCEPTED"],
            "pending": pending,
            "not_applicable": counts["NOT_APPLICABLE_TO_COMMUNITY"],
            "release_status": "COMMUNITY_ACCEPTED" if qualified else "PENDING",
            "gates": {
                gate: {"status": "COMMUNITY_ACCEPTED" if gate in gates else "PENDING", "evidence": gates.get(gate)}
                for gate in COMMUNITY_GATES
            },
            "acceptance_source": community_config["acceptance_source"],
        },
        "enterprise": {
            "applicable": len(rows),
            "blocked": len(rows),
            "release_status": "ENTERPRISE_BLOCKED",
            "gates": {gate: {"status": "BLOCKED_EXTERNAL_DEPENDENCY", "required_all": items}
                      for gate, items in predicates.items()},
            "acceptance_source": profiles["enterprise"]["acceptance_source"],
        },
        "requirements": rows,
    }


def render_checklist(report: dict) -> str:
    omega = report["omega"]
    anchors = {row["id"]: row for row in report["requirements"]}
    source = omega["source"]
    executed = report.get("executed_test_index", {})
    indexed_rows = executed.get("rows", {})
    counts = omega["candidate_evidence_counts"]
    lines = [
        "# OpsBlaze candidate checklist", "",
        f"Candidate commit `{report['source_commit']}`. Boxes track formal acceptance for the declared scope.", "",
        "## Scope and verification", "",
        f"- Community release: {report['community']['release_status']}. Formal Omega acceptance: {omega['community']['accepted']}.",
        f"- Enterprise release: {report['enterprise']['release_status']}. Formal Omega acceptance: {omega['enterprise']['accepted']}.",
        f"- Rows in scope: {sum(counts.values())}. Original blueprint anchors: {len(anchors)}.",
        "- Candidate evidence: " + ", ".join(f"{value} {key}" for key, value in sorted(counts.items())) + ".",
        f"- OMEGA input snapshot: {source['generated']}, reviewed commit `{source['reviewed_commit']}`.",
        f"- Source ledger SHA-256: `{source['ledger_sha256']}`. Source checklist SHA-256: `{source['checklist_sha256']}`.",
        "- Scope exclusions: " + ", ".join(f"{key} ({value})" for key, value in omega["exclusions"].items()) + ".",
        "- **FRESH** records cover unchanged paths. **STALE** records need re-verification.",
        "- **NOT_EVALUATED** means source or complete Git history is unavailable; current verification is not established.",
        "- **HISTORICAL_ONLY** identifies imported verification without a current evidence record.", "",
    ]
    if executed:
        lines.extend([
            "## Candidate test reports", "",
            "The attached test index lists executed Python tests in cited files. Each checklist criterion still needs an assertion-level review.", "",
        ])
        for suite in executed["suites"]:
            lines.append(f"- {suite['suite']}: {suite['passed']} passed. `{suite['file']}` SHA-256 `{suite['sha256']}`.")
        lines.append("")
    lines.extend(["## Requirements", ""])
    for row in omega["requirements"]:
        if row["id"] in omega["exclusions"]:
            continue
        record = row.get("engineering_evidence", {})
        status = record.get("freshness", "HISTORICAL_ONLY")
        anchor = anchors.get(row["original_id"], {})
        residual = row["residual_risk"]
        remaining = (
            residual if residual not in {"", "—", "-"} else "Apply the acceptance criterion above."
        )
        checks = row["evidence_required"]
        profiles = row["verification"]
        current = row.get("current_verification", {})
        lines.extend([
            f"- [ ] **{row['id']}** {row['requirement']}",
            f"  - Scope: {row['domain']}, {row['origin']}, {row['classification']}, {row['priority']}.",
            f"  - Source: {row['source_document']}, {row['source_section']}.",
            f"  - Traceability: blueprint anchor {row['original_id'] or 'none'}, decomposed parent {row['parent_id'] or 'none'}.",
            f"  - Acceptance criterion: {row['acceptance_criterion']}",
            f"  - Verify: {row['verification_method']}",
            f"  - Required positive evidence: {checks['positive']}",
            f"  - Required negative evidence: {checks['negative']}",
            f"  - Reviewer requirement: {row['reviewer_requirement']}",
            f"  - Community: {row['applicability']['community']}. Enterprise: {row['applicability']['enterprise']}.",
            (f"  - Imported verification: Community {profiles['community']}, Enterprise {profiles['enterprise']}. "
             f"Candidate evidence: {status}."),
            "  - Implementation references: " + (", ".join(row["implementation_reference"]) or "none cited."),
            "  - Runtime consumers: " + (", ".join(row["runtime_consumer"]) or "none cited."),
            "  - Test references: " + (", ".join(row["test_reference"]) or "none cited."),
            "  - Standards: " + (", ".join(row["standards"]) or "none cited."),
            (f"  - Historical evidence: {row['executed_evidence']} Recorded source commit "
             f"`{row['source_commit']}`. Environment {row['verification_environment']}."),
            f"  - Remaining evidence: {remaining}",
        ])
        if anchor.get("remaining"):
            lines.append(f"  - Original blueprint anchor notes: {anchor['remaining']}")
        if record:
            lines.append(f"  - {record['profile']} evidence at `{record['commit']}` "
                         f"({record['verification']}, {status}): {record['evidence']}")
            lines.append(f"  - Candidate evidence environment: {record['environment']}.")
            lines.append("  - Candidate evidence paths: " + ", ".join(record["covered_paths"]) + ".")
        for profile in PROFILES:
            dependencies = row["profile_dependencies"][profile]
            lines.append(f"  - {profile.title()} dependencies: " + (", ".join(dependencies) or "none") + ".")
            if profile in current:
                lines.append(f"  - Current {profile} engineering verification: {current[profile]}.")
        if row["id"] in indexed_rows:
            indexed = indexed_rows[row["id"]]
            matches = ", ".join(f"{file} ({len(cases)})" for file, cases in indexed["executed_python_references"].items())
            unconfirmed = ", ".join(indexed["other_or_unconfirmed_references"])
            lines.append(f"  - Executed Python references: {matches or 'none in this index'}.")
            if unconfirmed:
                lines.append(f"  - References outside the Python index: {unconfirmed}.")
        if row["id"] in omega["manual_acceptance"]:
            lines.append(f"  - Manual acceptance pending: {omega['manual_acceptance'][row['id']]}")
    lines.extend(["", "## Community release gates", ""])
    for gate, rule in report["community"]["gates"].items():
        lines.append(f"- **{gate}** {rule['status']}. Evidence: {rule['evidence'] or 'pending'}.")
    lines.extend(["", "## External production gates", ""])
    for gate, rule in report["enterprise"]["gates"].items():
        lines.append(f"- **{gate}** {rule['status']}")
        lines.extend(f"  - {item}" for item in rule["required_all"])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs", type=Path, default=Path("docs"))
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--checklist", action="store_true", help="print the scoped Markdown candidate checklist")
    parser.add_argument("--executed-tests", type=Path, help="attach an exact-commit CI test index")
    parser.add_argument("--source-commit")
    parser.add_argument("--decision", action="store_true", help="emit an artifact-bound release decision")
    parser.add_argument("--artifact", type=Path, help="completed artifact to hash for a release decision")
    args = parser.parse_args()
    if args.checklist and (not args.source_commit or args.summary or args.decision or args.artifact):
        parser.error("--checklist requires --source-commit and a standalone report")
    if args.source_commit is not None and FULL_SHA.fullmatch(args.source_commit) is None:
        parser.error("source commit must be a full lowercase Git SHA")
    if args.decision and (not args.source_commit or args.artifact is None):
        parser.error("a release decision requires --source-commit and --artifact")
    if args.artifact is not None and not args.decision:
        parser.error("--artifact requires --decision")
    report = release_requirements(args.docs, args.source_commit)
    if args.executed_tests:
        try:
            index = json.loads(args.executed_tests.read_bytes())
            in_scope = {row["id"] for row in report["omega"]["requirements"]} - report["omega"]["exclusions"].keys()
            if not args.source_commit or index["source_commit"] != args.source_commit or index["rows"].keys() != in_scope:
                raise ValueError("test index must match the candidate commit and every in-scope requirement")
            if not isinstance(index["suites"], list) or any(
                not isinstance(item["executed_python_references"], dict)
                or not isinstance(item["other_or_unconfirmed_references"], list)
                for item in index["rows"].values()
            ):
                raise ValueError("test index must contain suites and per-row references")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            parser.error(f"invalid executed test index: {exc}")
        report["executed_test_index"] = index
    if args.checklist:
        sys.stdout.buffer.write(render_checklist(report).encode("utf-8"))
        return
    report["report_kind"] = "requirements_inventory"
    if args.decision:
        if not args.artifact.is_file():
            parser.error("the release artifact must be a readable file")
        try:
            with args.artifact.open("rb") as file:
                digest = file_digest(file, "sha256").hexdigest()
                file.seek(0)
                with tarfile.open(fileobj=file, mode="r:gz") as archive:
                    markers = [
                        member for member in archive
                        if member.name in ("SOURCE_COMMIT", "./SOURCE_COMMIT")
                    ]
                    expected = f"{args.source_commit}\n".encode("ascii")
                    if len(markers) != 1 or not markers[0].isfile() or markers[0].size != len(expected):
                        parser.error("the release artifact must contain one valid SOURCE_COMMIT file")
                    with archive.extractfile(markers[0]) as marker:
                        if marker.read() != expected:
                            parser.error("the release artifact source commit does not match --source-commit")
        except (OSError, EOFError, tarfile.TarError) as exc:
            parser.error(f"could not read the release artifact: {exc}")
        report["report_kind"] = "release_decision"
        report["artifact_sha256"] = digest
    if args.summary or args.decision:
        del report["requirements"]
        del report["omega"]["requirements"]
        del report["omega"]["original_anchors"]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
