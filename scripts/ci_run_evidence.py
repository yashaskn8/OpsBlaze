"""Read-only, exact-commit lab CI evidence from the authenticated GitHub CLI."""

import argparse
import json
import re
import subprocess

REPO = "yashaskn8/OpsBlaze"
WORKFLOW = "OpsBlaze CI and release evidence"
REQUIRED = (
    "Workflow and repository policy",
    "Python quality, unit tests and coverage",
    "Security regression and adversarial tests",
    "Python and npm vulnerability gates",
    "React TypeScript production build",
    "Native Temporal workflow and replay tests",
    "PostgreSQL migrations, isolation and Temporal E2E",
    "CodeQL python analysis",
    "CodeQL javascript-typescript analysis",
    "Attested release candidate (NO deployment)",
    "Clean runner installation and simulator recovery",
)
FIELDS = "databaseId,headSha,headBranch,event,status,conclusion,url,workflowName"


def gh_json(*args):
    result = subprocess.run(
        ["gh", *args, "--repo", REPO], capture_output=True, check=True, timeout=30,
    )
    return json.loads(result.stdout)


def validate_run(run, commit):
    if (not isinstance(run, dict) or run.get("headSha") != commit
            or run.get("headBranch") != "main" or run.get("workflowName") != WORKFLOW
            or run.get("event") not in {"push", "workflow_dispatch"}
            or type(run.get("databaseId")) is not int or run["databaseId"] <= 0
            or run.get("url") != f"https://github.com/{REPO}/actions/runs/{run['databaseId']}"):
        raise ValueError("workflow run does not match requested main commit")


def summarize(run, commit):
    validate_run(run, commit)
    jobs = run.get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("missing workflow jobs")
    found = {}
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            raise ValueError("invalid workflow job")
        name = job["name"]
        if name in found:
            raise ValueError("duplicate workflow job")
        found[name] = job
    checks = {}
    for name in REQUIRED:
        job = found.get(name)
        if job is None:
            checks[name] = {"state": "MISSING"}
            continue
        complete = job.get("status") == "completed"
        passed = complete and job.get("conclusion") == "success"
        state = "PASSED" if passed else "FAILED" if complete else "PENDING"
        checks[name] = {"state": state}
        job_id = job.get("databaseId")
        if type(job_id) is int and job_id > 0:
            checks[name]["job_id"] = job_id
    passed = (run.get("status") == "completed" and run.get("conclusion") == "success"
              and all(check["state"] == "PASSED" for check in checks.values()))
    return {"source_commit": commit, "run_id": run["databaseId"], "run_url": run["url"],
            "state": "LAB_CI_PASSED" if passed else "LAB_CI_UNVERIFIED_OR_FAILED",
            "jobs": checks, "enterprise_qualified": False}


def inspect(commit):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("full lowercase commit SHA required")
    runs = gh_json("run", "list", "--workflow", "ci.yml", "--branch", "main",
                   "--commit", commit, "--limit", "20", "--json", FIELDS)
    if not isinstance(runs, list):
        raise ValueError("invalid workflow list")
    eligible = [run for run in runs if isinstance(run, dict) and run.get("event") in {"push", "workflow_dispatch"}]
    if not eligible:
        return {"source_commit": commit, "state": "NO_MATCHING_RUN", "enterprise_qualified": False}
    # gh run list is newest-first. Never substitute a previous successful commit.
    chosen = eligible[0]
    validate_run(chosen, commit)
    detail = gh_json("run", "view", str(chosen["databaseId"]), "--json", FIELDS + ",jobs")
    validate_run(detail, commit)
    if detail["databaseId"] != chosen["databaseId"]:
        raise ValueError("workflow run identity changed")
    return summarize(detail, commit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        report = inspect(args.commit)
    except (ValueError, OSError, subprocess.SubprocessError):
        report = {"state": "EVIDENCE_UNAVAILABLE", "enterprise_qualified": False}
    print(json.dumps(report, indent=2))
    return 0 if report["state"] == "LAB_CI_PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
