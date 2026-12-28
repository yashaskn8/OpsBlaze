"""Check static Python import cycles and report modules affected by a proposed change."""

import argparse
import ast
import json
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

Graph = dict[str, set[str]]


def module_paths(root: Path) -> dict[str, Path]:
    """Resolve project modules without importing or executing application code."""
    paths: dict[str, Path] = {}
    for folder in ("backend", "scripts", "migrations", "tests"):
        for path in sorted((root / folder).rglob("*.py")):
            if len(paths) >= 5000 or path.stat().st_size > 2_000_000 or path.is_symlink():
                raise ValueError(f"unsupported source or limit exceeded: {path}")
            name = ".".join(path.relative_to(root).with_suffix("").parts).removesuffix(".__init__")
            if name in paths:
                raise ValueError(f"ambiguous module: {name}")
            paths[name] = path
    if not paths:
        raise ValueError("empty source tree")
    return paths


def dependencies(root: Path) -> Graph:
    paths = module_paths(root)
    graph: Graph = {}
    for name, path in paths.items():
        package = name if path.stem == "__init__" else name.rpartition(".")[0]
        imports: set[str] = set()
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                for alias in node.names:
                    child = f"{base}.{alias.name}"
                    imports.add(child if child in paths else base)
        graph[name] = imports.intersection(paths)
    return graph


def check_cycles(graph: Graph) -> None:
    TopologicalSorter({name: sorted(edges) for name, edges in graph.items()}).prepare()


def impact(graph: Graph, module: str) -> list[str]:
    """Find reverse import closure. This is a review aid, never an exemption from tests."""
    if module not in graph:
        raise ValueError(f"unknown module: {module}")
    callers: dict[str, set[str]] = defaultdict(set)
    for name, edges in graph.items():
        for edge in edges:
            callers[edge].add(name)
    seen = {module}
    pending = [module]
    while pending:
        new = callers[pending.pop()] - seen
        seen.update(new)
        pending.extend(new)
    return sorted(seen - {module})


def symbol_report(root: Path, module: str) -> dict:
    """Report syntactic references, never infer a runtime target from a method name."""
    paths = module_paths(root)
    if module not in paths:
        raise ValueError("unknown module")
    path = paths[module]
    package = module if path.stem == "__init__" else module.rpartition(".")[0]
    tree = ast.parse(path.read_bytes(), filename=str(path))
    aliases = {}
    definitions = []
    references = []
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            for item in node.names:
                aliases[item.asname or item.name] = f"{base}.{item.name}"
        elif isinstance(node, ast.Import):
            for item in node.names:
                head = item.name.split(".")[0]
                aliases[item.asname or head] = item.name if item.asname else head
        elif isinstance(node, kinds):
            aliases[node.name] = f"{module}.{node.name}"

    def record(owner: str, expr: ast.expr, kind: str, local: set[str]) -> None:
        target = expr
        parts = []
        while isinstance(target, ast.Attribute):
            parts.append(target.attr)
            target = target.value
        name = None
        if isinstance(target, ast.Name) and target.id not in local and target.id in aliases:
            name = ".".join([aliases[target.id], *reversed(parts)])
        references.append({"owner": owner, "line": expr.lineno, "kind": kind,
                           "name": name, "resolution": "lexical" if name else "unresolved"})

    def visit(node: ast.AST, owner: str, local: set[str]) -> None:
        if isinstance(node, kinds):
            owner = f"{owner}.{node.name}"
            definitions.append({"symbol": owner, "line": node.lineno, "kind": type(node).__name__})
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    record(owner, base, "inherits", local)
            else:
                # Conservatively exclude locally shadowed names from import lookup.
                local = local.copy()
                for child in ast.walk(node):
                    if isinstance(child, ast.arg):
                        local.add(child.arg)
                    elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                        local.add(child.id)
                    elif isinstance(child, ast.alias):
                        local.add(child.asname or child.name.split(".")[0])
                    elif child is not node and isinstance(child, kinds):
                        local.add(child.name)
        if isinstance(node, ast.Call):
            record(owner, node.func, "call", local)
        for child in ast.iter_child_nodes(node):
            visit(child, owner, local)

    visit(tree, module, set())
    return {"module": module, "path": path.relative_to(root).as_posix(),
            "definitions": definitions, "references": references,
            "limit": "Lexical names only. Rebinding, descriptors and dynamic calls require review."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--impact", metavar="MODULE")
    parser.add_argument("--symbols", metavar="MODULE")
    args = parser.parse_args()
    try:
        graph = dependencies(Path(__file__).resolve().parents[1])
        check_cycles(graph)
        result = {"modules": len(graph), "edges": sum(map(len, graph.values())),
                  "cycles": [], "affected": impact(graph, args.impact) if args.impact else None}
        if args.symbols:
            result["symbols"] = symbol_report(Path(__file__).resolve().parents[1], args.symbols)
        print(json.dumps(result))
    except CycleError as exc:
        print(json.dumps({"cycle": list(reversed(exc.args[1]))}))
        return 1
    except (OSError, SyntaxError, ValueError, ImportError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
