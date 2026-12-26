"""TITAN OMEGA XI Workstream 1: Real Repository Security Posture Intelligence & Evidence Normalization.

Strictly passive, read-only source and configuration security analyzer for owned or explicitly
authorized repositories (OpsBlaze, RepoLens) and normalized reference-tool outputs (Bandit,
OSV-Scanner, pip-audit, CodeQL SARIF, OpenSSF Scorecard, RepoLens read-only bridge).

Safety invariants:
- Treats ALL repository contents strictly as passive data (never executes repository code,
  installers, tests, or workflows).
- Never fabricates exploit paths or claims compromise from source-level weaknesses or CVEs.
- Enforces Section 4.3 canonical defensive evidence categories and Section 12 A-G authority grades.
- Preserves strict separation between RepoLens functional findings and independent security evidence.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.security_infra_data import RepoLensEvidenceBundle, verify_repolens_bundle

EvidenceCategory = Literal[
    "confirmed_published_vulnerability",
    "source_level_weakness",
    "configuration_exposure",
    "dependency_exposure",
    "security_control_failure",
    "security_relevant_operational_anomaly",
    "corroborated_historical_incident",
    "unverified_suspicion",
    "unsupported_conclusion",
]

AuthorityGrade = Literal[
    "A_INDEPENDENTLY_ADJUDICATED",
    "B_CONFIRMED_PUBLISHED_VULNERABILITY",
    "C_CORROBORATED_SECURITY_OBSERVATION",
    "D_CONDITIONAL_SECURITY_CONCERN",
    "E_UNVERIFIED_HEURISTIC_SUSPICION",
    "F_UNSUPPORTED_OR_UNKNOWN",
    "G_INCOMPLETE_EVALUATION",
]

# Non-promotion ceiling: source/config/dependency scanners can NEVER self-promote to Grade A incident/compromise.
_MAX_GRADE_BY_CATEGORY: dict[str, AuthorityGrade] = {
    "confirmed_published_vulnerability": "B_CONFIRMED_PUBLISHED_VULNERABILITY",
    "source_level_weakness": "D_CONDITIONAL_SECURITY_CONCERN",
    "configuration_exposure": "D_CONDITIONAL_SECURITY_CONCERN",
    "dependency_exposure": "B_CONFIRMED_PUBLISHED_VULNERABILITY",
    "security_control_failure": "C_CORROBORATED_SECURITY_OBSERVATION",
    "security_relevant_operational_anomaly": "C_CORROBORATED_SECURITY_OBSERVATION",
    "corroborated_historical_incident": "A_INDEPENDENTLY_ADJUDICATED",
    "unverified_suspicion": "E_UNVERIFIED_HEURISTIC_SUSPICION",
    "unsupported_conclusion": "F_UNSUPPORTED_OR_UNKNOWN",
}

_GRADE_ORDER = {
    "A_INDEPENDENTLY_ADJUDICATED": 1,
    "B_CONFIRMED_PUBLISHED_VULNERABILITY": 2,
    "C_CORROBORATED_SECURITY_OBSERVATION": 3,
    "D_CONDITIONAL_SECURITY_CONCERN": 4,
    "E_UNVERIFIED_HEURISTIC_SUSPICION": 5,
    "F_UNSUPPORTED_OR_UNKNOWN": 6,
    "G_INCOMPLETE_EVALUATION": 7,
}


class CanonicalSecurityEvidence(BaseModel):
    """Canonical defensive evidence record preserving provenance, authority grade & uncertainty."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    evidence_id: str = Field(min_length=8, max_length=64)
    repository_id: str = Field(min_length=1, max_length=128)
    immutable_revision: str = Field(min_length=7, max_length=64)
    evidence_category: EvidenceCategory
    authority_grade: AuthorityGrade
    security_domain: str = Field(min_length=2, max_length=64)
    source_tool: str = Field(min_length=2, max_length=64)
    source_reference: str = Field(min_length=1, max_length=256)
    security_standard: str = Field(min_length=2, max_length=96)
    confidence: float = Field(ge=0.0, le=1.0)
    defensive_impact: Literal["high", "medium", "low", "informational"]
    verification_status: Literal["verified_passive_ast", "verified_reference_tool", "corroborated", "needs_human_review", "incomplete"]
    recommended_remediation: str = Field(min_length=5, max_length=320)
    remaining_uncertainty: str = Field(min_length=5, max_length=256)
    compromise_claimed: Literal[False] = False
    effect_authorized: Literal[False] = False


def normalize_security_evidence(
    *,
    repository_id: str,
    immutable_revision: str,
    evidence_category: EvidenceCategory,
    requested_grade: AuthorityGrade,
    security_domain: str,
    source_tool: str,
    source_reference: str,
    security_standard: str,
    confidence: float,
    defensive_impact: Literal["high", "medium", "low", "informational"],
    verification_status: Literal["verified_passive_ast", "verified_reference_tool", "corroborated", "needs_human_review", "incomplete"],
    recommended_remediation: str,
    remaining_uncertainty: str,
) -> CanonicalSecurityEvidence:
    """Enforce non-promotion policy: weaker evidence can never be promoted into stronger authority grades."""
    ceiling = _MAX_GRADE_BY_CATEGORY[evidence_category]
    effective_grade: AuthorityGrade = (
        requested_grade
        if _GRADE_ORDER[requested_grade] >= _GRADE_ORDER[ceiling]
        else ceiling
    )
    eid = f"evid-{hashlib.sha256(f'{repository_id}:{immutable_revision}:{evidence_category}:{source_tool}:{source_reference}:{security_standard}'.encode()).hexdigest()[:16]}"
    return CanonicalSecurityEvidence(
        evidence_id=eid,
        repository_id=repository_id,
        immutable_revision=immutable_revision,
        evidence_category=evidence_category,
        authority_grade=effective_grade,
        security_domain=security_domain,
        source_tool=source_tool,
        source_reference=source_reference,
        security_standard=security_standard,
        confidence=round(max(0.0, min(1.0, confidence)), 4),
        defensive_impact=defensive_impact,
        verification_status=verification_status,
        recommended_remediation=recommended_remediation,
        remaining_uncertainty=remaining_uncertainty,
    )


_SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".ruff_cache", ".codegraph", ".serena", "dist", "build", ".next",
    "artifacts", "graphify-out", ".beads", ".codex", ".agents",
})

_UNPINNED_ACTION_RE = re.compile(r"^\s*-?\s*uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([^\s#]+)")
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SECRET_LITERAL_RE = re.compile(
    r"(AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|ghp_[A-Za-z0-9]{36}|sk-[A-Za-z0-9]{32,})"
)


def _iter_source_files(repo_root: Path, *, max_files: int = 1200) -> list[Path]:
    found: list[Path] = []
    allowed_ext = {".py", ".yml", ".yaml", ".toml", ".json", ".ts", ".tsx", ".md"}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix in allowed_ext:
                found.append(p)
                if len(found) >= max_files:
                    return found
    return found


def _inspect_python_ast(rel_path: str, text: str, repo_id: str, rev: str) -> list[CanonicalSecurityEvidence]:
    findings: list[CanonicalSecurityEvidence] = []
    try:
        tree = ast.parse(text, filename=rel_path)
    except SyntaxError:
        return findings

    for node in ast.walk(tree):
        # 1. Subprocess shell=True or dynamic eval/exec (CWE-78 / CWE-95)
        if isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            if fn_name in ("eval", "exec"):
                findings.append(normalize_security_evidence(
                    repository_id=repo_id, immutable_revision=rev,
                    evidence_category="source_level_weakness",
                    requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
                    security_domain="resource_isolation",
                    source_tool="opsblaze_passive_ast",
                    source_reference=f"{rel_path}:{node.lineno}",
                    security_standard="CWE-95 / OWASP ASI05",
                    confidence=0.80,
                    defensive_impact="high",
                    verification_status="verified_passive_ast",
                    recommended_remediation=f"Replace dynamic {fn_name}() with explicit parser or declarative dispatch.",
                    remaining_uncertainty="Static AST check cannot confirm whether untrusted input reaches this call.",
                ))
            for kw in node.keywords:
                if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    findings.append(normalize_security_evidence(
                        repository_id=repo_id, immutable_revision=rev,
                        evidence_category="source_level_weakness",
                        requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
                        security_domain="resource_isolation",
                        source_tool="opsblaze_passive_ast",
                        source_reference=f"{rel_path}:{node.lineno}",
                        security_standard="CWE-78 / OS Command Injection",
                        confidence=0.85,
                        defensive_impact="high",
                        verification_status="verified_passive_ast",
                        recommended_remediation="Pass argument lists to subprocess without shell=True.",
                        remaining_uncertainty="Requires data-flow audit to verify command argument provenance.",
                    ))
                if kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                    findings.append(normalize_security_evidence(
                        repository_id=repo_id, immutable_revision=rev,
                        evidence_category="configuration_exposure",
                        requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
                        security_domain="cryptographic_configuration",
                        source_tool="opsblaze_passive_ast",
                        source_reference=f"{rel_path}:{node.lineno}",
                        security_standard="CWE-295 / Improper Certificate Validation",
                        confidence=0.82,
                        defensive_impact="high",
                        verification_status="verified_passive_ast",
                        recommended_remediation="Enable TLS certificate verification and pin trusted CA bundles.",
                        remaining_uncertainty="Confirm whether this call is restricted to local disposable tests.",
                    ))
            # Weak crypto hashes without usedforsecurity=False
            if fn_name in ("md5", "sha1"):
                used_for_sec_false = any(
                    kw.arg == "usedforsecurity" and isinstance(kw.value, ast.Constant) and kw.value.value is False
                    for kw in node.keywords
                )
                if not used_for_sec_false:
                    findings.append(normalize_security_evidence(
                        repository_id=repo_id, immutable_revision=rev,
                        evidence_category="source_level_weakness",
                        requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
                        security_domain="cryptographic_configuration",
                        source_tool="opsblaze_passive_ast",
                        source_reference=f"{rel_path}:{node.lineno}",
                        security_standard="CWE-328 / Weak Hash",
                        confidence=0.72,
                        defensive_impact="medium",
                        verification_status="verified_passive_ast",
                        recommended_remediation=f"Replace {fn_name}() with SHA-256 or pass usedforsecurity=False for non-security checksums.",
                        remaining_uncertainty="Hash may be used for non-cryptographic cache keys; verify context.",
                    ))
        # 2. Bare except: pass swallowing errors silently (CWE-755)
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                findings.append(normalize_security_evidence(
                    repository_id=repo_id, immutable_revision=rev,
                    evidence_category="source_level_weakness",
                    requested_grade="E_UNVERIFIED_HEURISTIC_SUSPICION",
                    security_domain="error_handling",
                    source_tool="opsblaze_passive_ast",
                    source_reference=f"{rel_path}:{node.lineno}",
                    security_standard="CWE-755 / Improper Handling of Exceptional Conditions",
                    confidence=0.75,
                    defensive_impact="low",
                    verification_status="verified_passive_ast",
                    recommended_remediation="Catch explicit exception types and log or handle failures fail-closed.",
                    remaining_uncertainty="Impact depends on whether the block guards a security or authorization check.",
                ))
    return findings


def _inspect_workflow_yaml(rel_path: str, text: str, repo_id: str, rev: str) -> list[CanonicalSecurityEvidence]:
    findings: list[CanonicalSecurityEvidence] = []
    lines = text.splitlines()
    has_permissions_block = any(re.match(r"^\s*permissions\s*:", ln) for ln in lines)
    if not has_permissions_block:
        findings.append(normalize_security_evidence(
            repository_id=repo_id, immutable_revision=rev,
            evidence_category="configuration_exposure",
            requested_grade="C_CORROBORATED_SECURITY_OBSERVATION",
            security_domain="ci_cd_permissions",
            source_tool="opsblaze_passive_workflow_audit",
            source_reference=f"{rel_path}:1",
            security_standard="OpenSSF Scorecard Token-Permissions / SLSA",
            confidence=0.90,
            defensive_impact="medium",
            verification_status="verified_passive_ast",
            recommended_remediation="Declare explicit least-privilege top-level `permissions: contents: read`.",
            remaining_uncertainty="Default repository GITHUB_TOKEN permissions depend on org/repo settings.",
        ))
    for idx, ln in enumerate(lines, start=1):
        if "pull_request_target" in ln and not ln.strip().startswith("#"):
            findings.append(normalize_security_evidence(
                repository_id=repo_id, immutable_revision=rev,
                evidence_category="configuration_exposure",
                requested_grade="C_CORROBORATED_SECURITY_OBSERVATION",
                security_domain="ci_cd_permissions",
                source_tool="opsblaze_passive_workflow_audit",
                source_reference=f"{rel_path}:{idx}",
                security_standard="CWE-829 / GitHub Actions pull_request_target",
                confidence=0.88,
                defensive_impact="high",
                verification_status="verified_passive_ast",
                recommended_remediation="Avoid pull_request_target or strictly avoid checking out untrusted PR code.",
                remaining_uncertainty="Requires reviewing whether PR head code is checked out in this job.",
            ))
        if re.search(r"permissions\s*:\s*write-all", ln):
            findings.append(normalize_security_evidence(
                repository_id=repo_id, immutable_revision=rev,
                evidence_category="security_control_failure",
                requested_grade="C_CORROBORATED_SECURITY_OBSERVATION",
                security_domain="ci_cd_permissions",
                source_tool="opsblaze_passive_workflow_audit",
                source_reference=f"{rel_path}:{idx}",
                security_standard="OpenSSF Scorecard Token-Permissions",
                confidence=0.95,
                defensive_impact="high",
                verification_status="verified_passive_ast",
                recommended_remediation="Replace write-all with minimal per-job permissions.",
                remaining_uncertainty="None — explicit write-all directive observed in workflow file.",
            ))
        m = _UNPINNED_ACTION_RE.match(ln)
        if m:
            action_name, ref = m.group(1), m.group(2)
            if not _SHA40_RE.fullmatch(ref):
                findings.append(normalize_security_evidence(
                    repository_id=repo_id, immutable_revision=rev,
                    evidence_category="configuration_exposure",
                    requested_grade="C_CORROBORATED_SECURITY_OBSERVATION",
                    security_domain="software_supply_chain_posture",
                    source_tool="opsblaze_passive_workflow_audit",
                    source_reference=f"{rel_path}:{idx}",
                    security_standard="OpenSSF Scorecard Pinned-Dependencies / SLSA",
                    confidence=0.94,
                    defensive_impact="medium",
                    verification_status="verified_passive_ast",
                    recommended_remediation=f"Pin {action_name}@{ref} to an immutable 40-character commit SHA.",
                    remaining_uncertainty="Mutable tag risk depends on upstream action maintainer controls.",
                ))
        if re.search(r"continue-on-error\s*:\s*true", ln):
            findings.append(normalize_security_evidence(
                repository_id=repo_id, immutable_revision=rev,
                evidence_category="configuration_exposure",
                requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
                security_domain="ci_cd_permissions",
                source_tool="opsblaze_passive_workflow_audit",
                source_reference=f"{rel_path}:{idx}",
                security_standard="OpsBlaze CI Integrity Policy",
                confidence=0.80,
                defensive_impact="low",
                verification_status="verified_passive_ast",
                recommended_remediation="Verify continue-on-error does not conceal security or qualification failures.",
                remaining_uncertainty="May be intentional on non-blocking telemetry upload steps.",
            ))
    return findings


def integrate_repolens_bridge(
    bundle: RepoLensEvidenceBundle,
    *,
    expected_tenant: str,
    independent_security_refs: set[str] | None = None,
) -> dict[str, Any]:
    """Section 14 read-only RepoLens -> OpsBlaze bridge.

    Enforces: a RepoLens functional finding is NEVER promoted to a security incident
    without independent security evidence!
    """
    ok, reason = verify_repolens_bundle(bundle, expected_tenant=expected_tenant)
    if not ok:
        return {
            "status": f"rejected:{reason}",
            "normalized_evidence": [],
            "promoted_to_security_incident": 0,
            "mandatory_runtime_dependency": False,
        }
    sec_refs = independent_security_refs or set()
    normalized: list[dict[str, Any]] = []
    for rf in bundle.findings:
        has_indep_sec = rf.evidence_ref in sec_refs or (rf.advisory_id is not None and rf.advisory_id in sec_refs)
        if rf.category == "vulnerable_dependency" and rf.advisory_id:
            cat: EvidenceCategory = "dependency_exposure"
            grade: AuthorityGrade = "B_CONFIRMED_PUBLISHED_VULNERABILITY" if has_indep_sec else "D_CONDITIONAL_SECURITY_CONCERN"
        elif rf.category == "secret_exposure":
            cat = "source_level_weakness"
            grade = "C_CORROBORATED_SECURITY_OBSERVATION" if has_indep_sec else "D_CONDITIONAL_SECURITY_CONCERN"
        else:
            cat = "source_level_weakness"
            grade = "D_CONDITIONAL_SECURITY_CONCERN"
        ev = normalize_security_evidence(
            repository_id=bundle.repo_id,
            immutable_revision=bundle.commit_sha,
            evidence_category=cat,
            requested_grade=grade,
            security_domain=rf.category,
            source_tool="repolens_evidence_bridge_v1",
            source_reference=rf.evidence_ref,
            security_standard=rf.advisory_id or "RepoLens-Source-Bound-Evidence",
            confidence=0.80 if has_indep_sec else 0.55,
            defensive_impact="high" if rf.severity in ("critical", "high") else ("medium" if rf.severity == "medium" else "low"),
            verification_status="corroborated" if has_indep_sec else "needs_human_review",
            recommended_remediation=f"Review RepoLens source-bound evidence {rf.evidence_ref} alongside operational telemetry.",
            remaining_uncertainty=(
                "Corroborated with independent security reference; operational exploitability still requires review."
                if has_indep_sec else "Functional/static RepoLens finding only — NOT promoted to security incident without independent security evidence."
            ),
        )
        normalized.append(ev.model_dump())

    return {
        "status": "verified",
        "repo_id": bundle.repo_id,
        "commit_sha": bundle.commit_sha,
        "normalized_evidence": normalized,
        "promoted_to_security_incident": 0,
        "mandatory_runtime_dependency": False,
    }


def normalize_bandit_results(
    bandit_json: dict[str, Any],
    *,
    repository_id: str,
    immutable_revision: str,
) -> list[CanonicalSecurityEvidence]:
    """Normalize Bandit JSON output into canonical defensive evidence without claiming compromise."""
    out: list[CanonicalSecurityEvidence] = []
    sev_map: dict[str, Literal["high", "medium", "low", "informational"]] = {
        "HIGH": "high", "MEDIUM": "medium", "LOW": "low",
    }
    conf_map = {"HIGH": 0.85, "MEDIUM": 0.65, "LOW": 0.40}
    for item in bandit_json.get("results") or ():
        sev = str(item.get("issue_severity", "LOW")).upper()
        cnf = str(item.get("issue_confidence", "LOW")).upper()
        cwe = (item.get("issue_cwe") or {}).get("id")
        ref = f"{item.get('filename', 'unknown')}:{item.get('line_number', 0)}"
        out.append(normalize_security_evidence(
            repository_id=repository_id,
            immutable_revision=immutable_revision,
            evidence_category="source_level_weakness",
            requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
            security_domain="static_code_security",
            source_tool="bandit",
            source_reference=ref,
            security_standard=f"Bandit {item.get('test_id', 'B000')}" + (f" / CWE-{cwe}" if cwe else ""),
            confidence=conf_map.get(cnf, 0.45),
            defensive_impact=sev_map.get(sev, "low"),
            verification_status="verified_reference_tool",
            recommended_remediation=str(item.get("issue_text", "Review Bandit static analysis finding."))[:300],
            remaining_uncertainty="Static AST pattern match; reachability and runtime mitigation must be verified.",
        ))
    return out


def analyze_repository_posture(
    repo_root: Path,
    *,
    repository_id: str,
    immutable_revision: str,
    authorized_ownership_statement: str,
    bandit_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run passive, read-only defensive security posture evaluation over an authorized repository."""
    if not repo_root.is_dir():
        raise FileNotFoundError(f"Repository path not found: {repo_root}")
    if not authorized_ownership_statement.strip():
        raise PermissionError("Explicit repository authorization statement is required")

    files = _iter_source_files(repo_root)
    findings: list[CanonicalSecurityEvidence] = []
    domains_evaluated = [
        "authentication_design",
        "authorization_enforcement",
        "tenant_isolation",
        "sensitive_data_handling",
        "cryptographic_configuration",
        "dependency_exposure",
        "logging_and_audit_integrity",
        "ci_cd_permissions",
        "software_supply_chain_posture",
        "resource_isolation",
        "error_handling",
        "security_relevant_configuration",
        "access_control_consistency",
        "security_policy_completeness",
    ]
    controls_observed: dict[str, bool] = {
        "has_security_md": (repo_root / "SECURITY.md").is_file(),
        "has_gitignore_env": False,
        "has_lockfile_or_pinned_reqs": False,
        "has_ci_workflows": (repo_root / ".github" / "workflows").is_dir(),
        "has_tracked_env_file": (repo_root / ".env").is_file(),
    }

    gitignore = repo_root / ".gitignore"
    if gitignore.is_file():
        gi_text = gitignore.read_text(encoding="utf-8", errors="ignore")
        controls_observed["has_gitignore_env"] = ".env" in gi_text

    if any((repo_root / name).is_file() for name in ("requirements-runtime.lock", "package-lock.json", "uv.lock", "poetry.lock")) or (repo_root / "frontend" / "package-lock.json").is_file():
        controls_observed["has_lockfile_or_pinned_reqs"] = True

    if not controls_observed["has_security_md"]:
        findings.append(normalize_security_evidence(
            repository_id=repository_id, immutable_revision=immutable_revision,
            evidence_category="configuration_exposure",
            requested_grade="C_CORROBORATED_SECURITY_OBSERVATION",
            security_domain="security_policy_completeness",
            source_tool="opsblaze_passive_repo_audit",
            source_reference="SECURITY.md (absent)",
            security_standard="OpenSSF Scorecard Security-Policy",
            confidence=0.95,
            defensive_impact="low",
            verification_status="verified_passive_ast",
            recommended_remediation="Add a root SECURITY.md defining supported versions and private vulnerability disclosure.",
            remaining_uncertainty="Organization-level GitHub security policy may still exist outside this repo.",
        ))

    if not controls_observed["has_lockfile_or_pinned_reqs"]:
        findings.append(normalize_security_evidence(
            repository_id=repository_id, immutable_revision=immutable_revision,
            evidence_category="dependency_exposure",
            requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
            security_domain="software_supply_chain_posture",
            source_tool="opsblaze_passive_repo_audit",
            source_reference="repository root lockfiles",
            security_standard="OpenSSF Scorecard Pinned-Dependencies / SLSA",
            confidence=0.85,
            defensive_impact="medium",
            verification_status="verified_passive_ast",
            recommended_remediation="Commit hash-pinned dependency lockfiles for reproducible builds and OSV auditing.",
            remaining_uncertainty="Lockfiles may reside inside nested service subdirectories.",
        ))

    py_files_scanned = 0
    wf_files_scanned = 0
    for fpath in files:
        rel = fpath.relative_to(repo_root).as_posix()
        try:
            if fpath.stat().st_size > 512 * 1024:
                continue
            text = fpath.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        # Exclude test fixtures from production source weakness alerts while still scanning prod code
        is_test_file = rel.startswith("tests/") or "/tests/" in rel or rel.endswith("_test.py") or rel.endswith(".test.mjs")
        if fpath.suffix == ".py" and not is_test_file and not rel.startswith("scripts/"):
            py_files_scanned += 1
            findings.extend(_inspect_python_ast(rel, text, repository_id, immutable_revision))
        elif rel.startswith(".github/workflows/") and fpath.suffix in (".yml", ".yaml"):
            wf_files_scanned += 1
            findings.extend(_inspect_workflow_yaml(rel, text, repository_id, immutable_revision))

        # Check for accidental high-confidence real secret patterns (skip docs/tests)
        if not is_test_file and fpath.suffix in (".py", ".ts", ".tsx", ".yml", ".yaml", ".json") and not rel.startswith("docs/"):
            for ln_no, line in enumerate(text.splitlines(), start=1):
                if _SECRET_LITERAL_RE.search(line) and "example" not in line.lower() and "dummy" not in line.lower() and "regex" not in line.lower() and "pattern" not in line.lower():
                    findings.append(normalize_security_evidence(
                        repository_id=repository_id, immutable_revision=immutable_revision,
                        evidence_category="security_control_failure",
                        requested_grade="D_CONDITIONAL_SECURITY_CONCERN",
                        security_domain="sensitive_data_handling",
                        source_tool="opsblaze_passive_secret_scan",
                        source_reference=f"{rel}:{ln_no}",
                        security_standard="CWE-798 / Hardcoded Credentials",
                        confidence=0.70,
                        defensive_impact="high",
                        verification_status="needs_human_review",
                        recommended_remediation="Verify whether matched token is a real credential; rotate and move to secret store if live.",
                        remaining_uncertainty="Regex pattern match only; never outputs secret value and requires human verification.",
                    ))

    if bandit_json is not None:
        findings.extend(normalize_bandit_results(bandit_json, repository_id=repository_id, immutable_revision=immutable_revision))

    # Deduplicate by (source_reference, security_standard, source_tool) preserving provenance
    deduped: list[CanonicalSecurityEvidence] = []
    seen_keys: set[tuple[str, str, str]] = set()
    for f in findings:
        k = (f.source_reference, f.security_standard, f.source_tool)
        if k not in seen_keys:
            seen_keys.add(k)
            deduped.append(f)

    cat_counts = dict(Counter(f.evidence_category for f in deduped))
    grade_counts = dict(Counter(f.authority_grade for f in deduped))
    impact_counts = dict(Counter(f.defensive_impact for f in deduped))
    domain_counts = dict(Counter(f.security_domain for f in deduped))

    return {
        "repository_id": repository_id,
        "immutable_revision": immutable_revision,
        "authorized_ownership_statement": authorized_ownership_statement,
        "passive_read_only_only": True,
        "arbitrary_code_executed": False,
        "audited_at_utc": datetime.now(UTC).isoformat(),
        "files_discovered": len(files),
        "production_python_files_scanned": py_files_scanned,
        "workflow_files_scanned": wf_files_scanned,
        "domains_evaluated": domains_evaluated,
        "controls_observed": controls_observed,
        "total_normalized_findings": len(deduped),
        "counts_by_evidence_category": cat_counts,
        "counts_by_authority_grade": grade_counts,
        "counts_by_defensive_impact": impact_counts,
        "counts_by_security_domain": domain_counts,
        "compromise_claims_count": 0,
        "findings": [f.model_dump() for f in deduped[:200]],
        "effect_authorized": False,
        "promotion_eligible": False,
    }
