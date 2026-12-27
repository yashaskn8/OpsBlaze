"""Link successful exact-commit Python checks to the Omega rows citing them."""

import argparse
import json
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

SUITES = {
    "backend-tests.xml": "Unit and API tests",
    "advisory-sdk.xml": "Offline advisory SDK",
    "native-temporal.xml": "Native Temporal",
    "candidate-resume.xml": "Pinned baseline candidate resume",
    "native-postgres.xml": "Native PostgreSQL and Temporal",
}


MAX_JUNIT_BYTES = 16 * 1024 * 1024


class _JUnitTree(ElementTree.TreeBuilder):
    """Reject pathological shape before creating an unbounded object graph."""
    def __init__(self):
        super().__init__()
        self.depth = self.nodes = 0

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 32 or self.nodes > 200_000:
            raise ValueError("JUnit XML nesting or element limit exceeded")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def read_junit(report: Path):
    with report.open("rb") as stream:
        raw = stream.read(MAX_JUNIT_BYTES+1)
    if not raw or len(raw)>MAX_JUNIT_BYTES:
        raise ValueError("JUnit report is empty or exceeds byte limit")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("JUnit reports must be UTF-8") from None
    # JUnit from our test harness needs no DTD, entity declarations or alternate encoding.
    # Check the exact bounded buffer being parsed and hashed, not a separately opened file.
    if "\x00" in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("unsupported JUnit XML declaration")
    parser = ElementTree.XMLParser(target=_JUnitTree())
    try:
        parser.feed(text)
        root=parser.close()
    except ElementTree.ParseError:
        raise ValueError("invalid or truncated JUnit XML report") from None
    return sha256(raw).hexdigest(), root


def index_reports(omega: dict, reports: Path, source_commit: str) -> dict:
    if not re.fullmatch(r"[a-f0-9]{40}", source_commit):
        raise ValueError("evidence requires a full source commit")
    module_results = defaultdict(list)
    suite_results = []
    for filename, suite_label in SUITES.items():
        report = reports / filename
        digest, suites = read_junit(report)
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
