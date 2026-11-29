"""CI plugin. Each test selected for a required job must execute successfully."""

import os
from pathlib import Path

import pytest


class RequiredResults:
    def __init__(self):
        self.selected = set()
        self.passed = set()
        self.skipped = set()
        self.deselected = 0

    def pytest_collection_finish(self, session):
        self.selected = {item.nodeid for item in session.items}

    def pytest_deselected(self, items):
        self.deselected += len(items)

    def pytest_collectreport(self, report):
        if report.skipped:
            self.skipped.add(report.nodeid)

    def pytest_runtest_logreport(self, report):
        if report.skipped or getattr(report, "wasxfail", None):
            self.skipped.add(report.nodeid)
        elif report.when == "call" and report.passed:
            self.passed.add(report.nodeid)

    def pytest_sessionfinish(self, session, exitstatus):
        missing = self.selected - self.passed
        message = (f"Required tests: selected {len(self.selected)}, passed {len(self.passed)}, "
                   f"skipped/expected failures {len(self.skipped)}, deselected {self.deselected}.")
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter:
            reporter.write_line(message)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with Path(summary).open("a", encoding="utf-8") as stream:
                print(message, file=stream)
        if not exitstatus and (not self.selected or missing or self.skipped):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_configure(config):
    config.pluginmanager.register(RequiredResults())
