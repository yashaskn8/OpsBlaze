"""Measure the published RCAEval BARO ranker on metric-only, known-onset OpenRCA cases.

Not the full OpenRCA language task or the paper's change-detection evaluation. The adapter
does not add synthetic timestamps or fill missing bins. The upstream univariate method is
column-separable; columns with equal observed pre/post counts can be batched exactly.
"""

from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import math
import sys
import time
import types
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.causal_evidence_contract import (
    resolve_metric_entity,
    validate_metric_input,
)
from scripts.forward_omega_xiii_causal import prepare
from scripts.qualify_omega_xiii_causal import XII, digest, summarize
from scripts.run_titan_omega_xii_openrca import _record_ranking

PIN = ROOT / "docs/engineering/omega_xiii_rca/rcaeval_baro_source.json"


def official(root: Path) -> Callable[..., dict[str, Any]]:
    frozen = json.loads(PIN.read_text())
    for key, sha in frozen["sha256"].items():
        if digest(root / key) != sha:
            raise ValueError("changed upstream source: " + key)
    # Standalone executable: load only the two reviewed, hash-pinned modules, not a checkout's
    # __init__.py, arbitrary plugin entrypoints or other upstream code. Never pip-install from it.
    if any(x == "RCAEval" or x.startswith("RCAEval.") for x in sys.modules):
        raise ValueError("run this adapter in a fresh interpreter")
    for name in ("RCAEval", "RCAEval.io", "RCAEval.e2e"):
        module = types.ModuleType(name)
        module.__path__ = []
        sys.modules[name] = module
    for name in ("RCAEval.io.time_series", "RCAEval.e2e.baro"):
        spec = importlib.util.spec_from_file_location(
            name, root / (name.replace(".", "/") + ".py")
        )
        if not spec or not spec.loader:
            raise ValueError("invalid frozen source module")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules["RCAEval.e2e.baro"].baro


def rank(
    candidates: list[str],
    series: dict[str, tuple[list[float], list[float]]],
    method: Callable[..., dict[str, Any]],
) -> tuple[list[str], bool, int]:
    import pandas as pd

    validate_metric_input(candidates, series)
    groups: dict[tuple[int, int], dict[str, list[float]]] = defaultdict(dict)
    entities = set(candidates)
    for key, (pre, post) in sorted(series.items()):
        if (
            min(len(pre), len(post)) >= 5
            and resolve_metric_entity(key, entities) is not None
        ):
            groups[len(pre), len(post)][key] = [*pre, *post]
    scores = {}
    for (n_pre, _n_post), columns in groups.items():
        # Upstream API explicitly accepts a supplied anomaly boundary and does not need a time
        # column. dataset=None is its default; no benchmark-specific multivariate filters used.
        result = method(pd.DataFrame(columns), anomalies=[n_pre], dataset=None)
        metric_scores = result["scores"]
        if set(metric_scores) != set(columns) or any(
            not math.isfinite(x) for x in metric_scores.values()
        ):
            raise ValueError("nonfinite or missing upstream score")
        for col, value in metric_scores.items():
            owner = resolve_metric_entity(col, entities)
            scores[owner] = max(value, scores.get(owner, -math.inf))
    # Upstream output is metric-level; freeze maximum reported metric score per observed owner,
    # then deterministic lexical tie-break. Missing values rank last without fabricated evidence.
    return (
        sorted(candidates, key=lambda x: (-scores.get(x, -math.inf), x)),
        not bool(scores),
        len(scores),
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, required=True)
    p.add_argument("--upstream-source", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    start = time.monotonic()
    method = official(a.upstream_source)
    manifest = json.loads(XII.read_text())["dataset_file_sha256"]
    rows = []
    sources = {}
    for key, rec in manifest.items():
        if not isinstance(rec, dict):
            continue
        sy, d = key.split("/")
        metrics = {k: v for k, v in rec.items() if k.startswith("metric_")}
        sources[key] = metrics
        sources[sy + "/record.csv"] = manifest[sy + "/record.csv"]
        cases = prepare(a.data_dir, sy, d, metrics, manifest[sy + "/record.csv"])
        for c in cases:
            order, abstain, covered = rank(c["candidates"], c["series"], method)
            row = _record_ranking(c, order, confidence=0.0, abstain=abstain)
            row["confidence_kind"] = "UNCALIBRATED_BASELINE"
            row["candidate_set_sha256"] = hashlib.sha256(
                json.dumps(
                    sorted(c["candidates"]), ensure_ascii=False, separators=(",", ":")
                ).encode()
            ).hexdigest()
            row["scored_entities"] = covered
            rows.append(row)
        print(key, len(cases), flush=True)
    import pandas, sklearn

    output = {
        "scope": "fresh raw public 43 case metric-only OpenRCA, previously exposed, injection-time supplied; not external or full paper pipeline",
        "upstream": json.loads(PIN.read_text()),
        "adapter_sha256": digest(Path(__file__)),
        "input_sha256": sources,
        "versions": {"pandas": pandas.__version__, "sklearn": sklearn.__version__},
        "component_aggregation": "max of official unmodified positive post RobustScaler metric scores per observed owner; deterministic ties, no synthetic missing-value fill or pseudo-time feature; supplied onset via anomalies=[pre_count].",
        "summary": summarize(rows),
        "per_case": rows,
        "seconds": round(time.monotonic() - start, 2),
        "paper_detection_or_external_qualification": False,
    }
    a.out.write_text(
        json.dumps(output, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
    print(output["summary"]["combined"])


if __name__ == "__main__":
    main()
