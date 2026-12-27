"""Repeatable local repository diagnostics. Does not probe services or execute fixtures.

Use --npm-audit only for a public dependency inventory approved for registry lookup.
The default is offline. External scanner packages must already be installed.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path


def failed_checks(checks, mutable_workflow_refs):
    """Missing tools or malformed results must never be reported as a clean scan."""
    failures = []
    for name, result in checks.items():
        if (result.get("exit_status") != 0 or result.get("scan_output_unavailable")
            or result.get("dependency_advisories_unavailable") or result.get("files_with_scan_errors")
            or result.get("findings") or result.get("vulnerabilities", {}).get("total", 0)):
            failures.append(name)
    if mutable_workflow_refs:
        failures.append("immutable_workflow_actions")
    return failures


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--npm-audit", action="store_true")
    args = p.parse_args()
    root = args.root.resolve()

    def run(cmd, timeout=300):
        t = time.monotonic()
        try:
            completed = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout,
                                       env={**os.environ, "RAYON_NUM_THREADS": "1"})
            rc, out, err = completed.returncode, completed.stdout, completed.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            rc, out, err = None, "", type(exc).__name__
        return ({"command": cmd, "exit_status": rc, "elapsed_seconds": round(time.monotonic()-t, 3),
                 "stdout_sha256": hashlib.sha256(out.encode()).hexdigest(),
                 "stderr_sha256": hashlib.sha256(err.encode()).hexdigest()}, out)

    head = run(["git", "rev-parse", "HEAD"])[1].strip()
    tracked = [f for f in run(["git", "ls-files", "-z"])[1].split("\0") if f]
    checks = {}
    for key, cmd in [
        ("native_services", ["python", "scripts/check_native_services.py"]),
        ("tracked_secret_patterns", ["python", "scripts/check_secrets.py"]),
        ("compile", ["python", "-m", "compileall", "-q", "backend", "migrations", "scripts", "tests"]),
        ("ruff", ["ruff", "check", "backend", "migrations", "scripts", "tests", "--select", "F,W,B023,ISC004", "--output-format", "json"]),
        ("bandit", ["bandit", "-q", "-ll", "-ii", "-r", "backend", "-f", "json"]),
        ("migrations", ["python", "scripts/check_migrations.py"]),
    ]:
        result, stdout = run(cmd)
        if key in {"bandit", "ruff"}:
            try:
                doc = json.loads(stdout)
                if key == "bandit":
                    result["findings"] = [{"path":row["filename"], "line":row["line_number"],
                                           "rule":row["test_id"], "severity":row["issue_severity"],
                                           "confidence":row["issue_confidence"]} for row in doc["results"]]
                    result["python_LOC"] = doc["metrics"]["_totals"]["loc"]
                    result["files_with_scan_errors"] = [e.get("filename") for e in doc.get("errors",[])]
                else:
                    result["findings"] = [{"path":str(Path(row["filename"]).relative_to(root)), "line":row["location"]["row"],
                                           "rule":row["code"]} for row in doc]
            except (KeyError, ValueError):
                result["scan_output_unavailable"] = True
        else:
            result["summary"] = stdout.strip()[:600]
        checks[key] = result

    if args.npm_audit:
        receipt, result = run(["npm", "--prefix", "frontend", "audit", "--omit=dev", "--json",
                               "--fetch-timeout=25000", "--fetch-retries=0"])
        try:
            metadata = json.loads(result)["metadata"]
            receipt.update(metadata)
        except (ValueError, KeyError):
            receipt["dependency_advisories_unavailable"] = True
        checks["frontend_production_dependency_advisories"] = receipt

    # Inventory documents scope, not human review of every line or exploit testing.
    ifmatch = []
    for file in sorted(Path(root / "backend").rglob("*.py")):
        for fn in ast.parse(file.read_text()).body:
            if isinstance(fn, ast.AsyncFunctionDef) and any(a.arg == "if_match" for a in fn.args.args):
                calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
                unchecked = any(isinstance(n.func, ast.Attribute) and n.func.attr == "strip" and
                                isinstance(n.func.value, ast.Name) and n.func.value.id == "if_match"
                                for n in calls)
                ifmatch.append({"path": str(file.relative_to(root)), "route_handler": fn.name,
                                "manually_strips_any_number_of_quotes": unchecked,
                                "bounded_parser_present": any(isinstance(n.func, ast.Name) and
                                n.func.id in {"revision_precondition","state_precondition"} for n in calls)})
    workflows = []
    for f in tracked:
        if not (f.startswith(".github/workflows/") and f.endswith((".yml", ".yaml"))):
            continue
        for line,text in enumerate((root/f).read_text().splitlines(),1):
            m = re.match(r"\s*(?:-\s*)?uses:\s*([^#\s]+)", text)
            if m and not m[1].startswith("./") and not re.fullmatch(r"[^@]+@[0-9a-f]{40}", m[1]):
                workflows.append({"path": f, "line": line, "adjudication": "external action not immutable by full commit"})
    versions = {}
    for key, cmd in [('python',['python','-V']),('git',['git','--version']),('bandit',['bandit','--version']),
                     ('ruff',['ruff','--version']),('npm',['npm','--version'])]:
        versions[key] = run(cmd)[1].strip() if shutil.which(cmd[0]) else "unavailable"
    summary = {"observed_utc": datetime.now(UTC).isoformat(), "revision_before_evidence_write": head,
               "tracked_files":len(tracked), "counts_by_root": dict(Counter(x.split('/')[0] if '/' in x else '(root)' for x in tracked)),
               "tool_versions":versions,"checks":checks,"if_match_source_inventory":ifmatch,
               "mutable_external_workflow_action_refs":workflows,
               "scope_limits":["Static findings are not compromise or proof of security.",
                               "Bandit medium/high severity and confidence only, backend Python only.",
                               "Ruff is a correctness/style diagnostic, not a security classifier.",
                               "Four tracked-secret pattern families; not a complete secret detector.",
                               "npm optional lookup covers runtime advisory database, not dev dependencies or unknown vulnerabilities.",
                               "Migration head integrity is not a live PostgreSQL role or RLS exercise.",
                               "No live infrastructure, real effects, hostile payloads, or external system scans."]}
    failures = failed_checks(checks, workflows)
    summary["failed_or_inconclusive_checks"] = failures
    summary["gate_passed"] = not failures
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(summary,indent=2,sort_keys=True)+"\n")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
