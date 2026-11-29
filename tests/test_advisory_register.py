"""Guard the SDK ingress, transport methods and maintained evidence references."""

import ast
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
ADVISORY = "backend/investigator/advisory.py"
PROTOCOL = "backend/investigator/advisory_protocol.py"


def model_sites(source):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "openai":
            yield "sdk_import"
        elif isinstance(node, ast.Import) and any(a.name.split(".")[0] == "openai" for a in node.names):
            yield "sdk_import"
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            path = ast.unparse(node.func)
            if ".responses." in path or ".chat.completions." in path:
                yield path.rsplit(".", 1)[-1]


def test_runtime_model_sites_match_registered_protocols():
    sites = sorted(
        (file.relative_to(ROOT).as_posix(), site)
        for file in (ROOT / "backend").rglob("*.py")
        for site in model_sites(file.read_text(encoding="utf-8"))
    )
    assert sites == [(ADVISORY, "sdk_import"), (PROTOCOL, "create"), (PROTOCOL, "parse")]
    assert list(model_sites("from openai import AsyncOpenAI as Provider")) == ["sdk_import"]
    assert list(model_sites("client.responses.create(model='fixture')")) == ["create"]


def test_guardrail_register_links_real_negative_regressions():
    register = (ROOT / "docs/engineering/ADVISORY_REGISTER.md").read_text(encoding="utf-8")
    names = set(re.findall(r"`(test_\w+)`", register))
    assert names
    defined = {
        node.name for path in (ROOT / "tests").glob("*.py")
        for node in ast.parse(path.read_text(encoding="utf-8")).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert names <= defined
