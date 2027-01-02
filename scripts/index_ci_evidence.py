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
    "genesis34-sklearn18.xml": "Historical sklearn 1.8 trajectory parity",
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
    unique_nodes: set[str] = set()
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
            or any(suite.get(status) != "0" for status in ("errors", "failures", "skipped"))
            or any(case.find(status) is not None for case in cases for status in ("error", "failure", "skipped"))
        ):
            raise ValueError(f"{filename}: expected successful tests for {source_commit}")
        names = set()
        for case in cases:
            module = case.attrib["classname"]
            # Pytest xUnit2 stores both the module and test classes in classname.
            # OpsBlaze modules use snake_case and test classes use CamelCase.
            path = re.fullmatch(r"(tests(?:\.[a-z_][\w]*)+)((?:\.[A-Z][\w]*)*)", module)
            if path is None or not case.attrib["name"].startswith("test_"):
                raise ValueError(f"{filename}: unexpected test identity")
            module_path = path.group(1).replace(".", "/") + ".py"
            class_path = path.group(2).replace(".", "::")
            node = f"{module_path}{class_path}::{case.attrib['name']}"
            if node in names:
                raise ValueError(f"{filename}: duplicate test identity")
            names.add(node)
        # pytest >=9 can count successful unittest subtests in the suite total
        # while emitting a single testcase row for the enclosing selected node.
        # Do not accept a count mismatch on trust: require both harness properties,
        # bind all emitted IDs to the independently collected node roster, and
        # reconcile the total exactly. Legacy reports retain the strict old rule.
        props = [p for p in suite.findall("./properties/property")
                 if p.get("name") in {"opsblaze_selected_sha256", "opsblaze_passing_subtests"}]
        subpasses = 0
        if props:
            fields = {p.get("name"): p.get("value", "") for p in props}
            roster = "".join(node + "\n" for node in sorted(names)).encode("utf-8")
            count = fields.get("opsblaze_passing_subtests", "")
            if (len(props) != 2 or fields.get("opsblaze_selected_sha256") != sha256(roster).hexdigest()
                    or not re.fullmatch(r"0|[1-9][0-9]{0,8}", count)):
                raise ValueError(f"{filename}: required test roster does not reconcile")
            subpasses = int(count)
        if int(suite.get("tests", "-1")) != len(names) + subpasses:
            raise ValueError(f"{filename}: testcase and subtest counts do not reconcile")
        unique_nodes.update(names)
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
        "passed_test_executions": sum(suite["passed"] for suite in suite_results),
        "unique_passed_tests": len(unique_nodes),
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
