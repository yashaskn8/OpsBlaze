"""Link successful exact-commit Python checks to the Omega rows citing them."""

import argparse
import json
import re
from collections import defaultdict
from hashlib import file_digest
from pathlib import Path
from xml.etree import ElementTree

SUITES = {
    "backend-tests.xml": "Unit and API tests",
    "advisory-sdk.xml": "Offline advisory SDK",
    "native-temporal.xml": "Native Temporal",
    "candidate-resume.xml": "Pinned baseline candidate resume",
    "native-postgres.xml": "Native PostgreSQL and Temporal",
}


def index_reports(omega: dict, reports: Path, source_commit: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{40}", source_commit):
        raise ValueError("evidence requires a full source commit")
    module_results = defaultdict(list)
    suite_results = []
    for filename, suite_label in SUITES.items():
        report = reports / filename
        with report.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            suites = ElementTree.parse(stream).getroot()
        tests = suites.findall("./testsuite") if suites.tag == "testsuites" else [suites]
        if len(tests) != 1:
            raise ValueError(f"{filename}: expected one test suite")
        suite, = tests
        cases = suite.findall("testcase")
        if (
            suite.tag != "testsuite" or suite.get("name") != source_commit or not cases
            or int(suite.get("tests", "-1")) != len(cases)
            or any(suite.get(status) != "0" for status in ("errors", "failures", "skipped"))
            or any(case.find(status) is not None for case in cases for status in ("error", "failure", "skipped"))
        ):
            raise ValueError(f"{filename}: expected successful tests for {source_commit}")
        names = set()
        for case in cases:
            module = case.attrib["classname"]
            path = re.match(r"^(tests\.[\w.]+?)(?:\.[A-Z][\w]*)?$", module)
            if path is None or not case.attrib["name"].startswith("test_"):
                raise ValueError(f"{filename}: unexpected test identity")
            node = path.group(1).replace(".", "/") + ".py::" + case.attrib["name"]
            if node in names:
                raise ValueError(f"{filename}: duplicate test identity")
            names.add(node)
        for node in sorted(names):
            module_results[node.split("::", 1)[0]].append({"suite": filename, "test": node})
        suite_results.append({"file": filename, "suite": suite_label, "sha256": digest, "passed": len(names)})

    rows = {}
    for row in omega["requirements"]:
        if row["id"] in omega["exclusions"]:
            continue
        verified = {
            path: module_results[path] for path in dict.fromkeys(row["test_reference"]) if path in module_results
        }
        rows[row["id"]] = {
            "executed_python_references": verified,
            "other_or_unconfirmed_references": [
                path for path in dict.fromkeys(row["test_reference"]) if path not in verified
            ],
        }
    return {
        "source_commit": source_commit,
        "scope": "Executed tests from cited Python files. Each requirement still needs assertion-level review.",
        "suites": suite_results,
        "rows_with_executed_references": sum(bool(row["executed_python_references"]) for row in rows.values()),
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--reports", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    opts = parser.parse_args()
    ledger = json.loads(Path("docs/requirements-omega.json").read_bytes())
    result = index_reports(ledger, opts.reports, opts.source_commit)
    opts.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
