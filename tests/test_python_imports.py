from graphlib import CycleError
from pathlib import Path

import pytest

from scripts.check_python_imports import check_cycles, dependencies, impact


def test_relative_imports_aliases_and_transitive_test_impact(tmp_path: Path):
    pkg = tmp_path / "backend"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from . import api")
    (pkg / "api.py").write_text("from .model import Item as I")
    (pkg / "model.py").write_text("class Item: pass")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_api.py").write_text("import backend.api as api")
    graph = dependencies(tmp_path)
    check_cycles(graph)
    assert graph["backend.api"] == {"backend.model"}
    assert impact(graph, "backend.model") == ["backend", "backend.api", "tests.test_api"]
    with pytest.raises(ValueError, match="unknown"):
        impact(graph, "missing")
    (pkg / "model.py").write_text("from backend import api")
    with pytest.raises(CycleError):
        check_cycles(dependencies(tmp_path))


def test_missing_or_unparseable_inputs_cannot_report_success(tmp_path):
    with pytest.raises(ValueError, match="empty"):
        dependencies(tmp_path)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "bad.py").write_text("from . import (")
    with pytest.raises(SyntaxError):
        dependencies(tmp_path)


def test_symbols_distinguish_qualified_names_from_runtime_dispatch(tmp_path):
    from scripts.check_python_imports import symbol_report

    pkg = tmp_path / "backend"
    pkg.mkdir()
    source = pkg / "report.py"
    source.write_text(
        "from .base import Parent as Base\nimport backend.reader as r\n"
        "class Report(Base):\n    def build(self): return r.load()\n"
        "def local(r): return r.load()\n"
        "def indirect(): return factory()()\n"
        "raise RuntimeError('source must not execute')\n"
    )
    refs = symbol_report(tmp_path, "backend.report")["references"]
    assert {r["name"] for r in refs if r["kind"] == "inherits"} == {"backend.base.Parent"}
    assert next(r for r in refs if r["owner"].endswith("Report.build"))["name"] == "backend.reader.load"
    assert all(r["resolution"] == "unresolved" for r in refs if r["owner"].endswith(("local", "indirect")))
    source.write_text("def newer(): pass")
    assert symbol_report(tmp_path, "backend.report")["definitions"][0]["symbol"] == "backend.report.newer"
    with pytest.raises(ValueError, match="unknown"):
        symbol_report(tmp_path, "backend.missing")
