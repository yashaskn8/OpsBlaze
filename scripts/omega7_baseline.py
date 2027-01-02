"""Freeze structural observations, truth and matched passive predictions."""

import hashlib
import json
from pathlib import Path

from scripts import omega7_cases as cases
from scripts.omega4_score import digest
from scripts.omega5_workload import capture
from scripts.omega6_eval import ARMS, observe, project
from scripts.omega6_score import scoring, structural

LAB = Path(".venv/o7")
DOCS = Path("docs/engineering/titan_omega_vii")


def fingerprint(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def grade(windows, evidence, allowed, fixed=False):
    projected = (
        windows
        if allowed is None
        else [
            project(w, links, allowed)
            for w, links in zip(windows, evidence, strict=True)
        ]
    )
    return scoring(projected, fixed)


def baselines(windows, evidence, fixed=False):
    results = {}
    for name, allowed in {"status": None, **ARMS}.items():
        results[name], results[name + "_leaf"] = grade(
            windows, evidence, allowed, fixed
        )
    return results


def stamp(windows, evidence, truth, ranks):
    return digest([structural(windows), evidence, truth, ranks])


def main():
    manifest = []
    with capture() as collector, observe(cases) as evidence:
        for group in cases.FAULTS + cases.CONTROLS:
            for i in range(cases.N):
                windows, truth = cases.trial(collector, group, i)
                manifest.append(
                    stamp(windows, evidence, truth, baselines(windows, evidence))
                )
                evidence.clear()
            print(group, flush=True)
    report = {
        "generator": fingerprint(cases.__file__),
        "grader": fingerprint(__file__),
        "protocol": fingerprint(DOCS / "protocol.md"),
        "manifest": digest(manifest),
        "windows": len(manifest),
    }
    LAB.mkdir(exist_ok=True, parents=True)
    (LAB / "freeze.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report)


if __name__ == "__main__":
    main()
