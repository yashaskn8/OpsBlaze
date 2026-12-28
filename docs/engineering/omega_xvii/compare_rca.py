"""Matched local RCAEval component replay. No answers are read during ranking."""

import hashlib
import json
import sys
from pathlib import Path
from time import process_time

import numpy as np

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case


def records(path: Path):
    return [json.loads(row) for row in path.read_bytes().splitlines() if row]


def predict(path: Path, out: Path) -> None:
    cases = records(path / "rcaeval/rcaeval_heldout_cases.jsonl")
    rich = {r["anon_id"]: r for r in records(path / "rcaeval_v2/enriched_heldout.jsonl")}
    if len(cases) != len({c["anon_id"] for c in cases}) or len(cases) != 370:
        raise ValueError("unexpected observation roster")
    policies = {
        "default": CausalEngineConfig(),
        "peer_and_onset": CausalEngineConfig(
            enable_directional_peer_control=True, enable_boundary_step_contrast=True,
            enable_coarse_bin_onset=True, enable_edge_latency_attribution=True,
        ),
    }
    with out.open("x", encoding="utf8") as stream:
        for case in cases:
            identifier = case["anon_id"]
            extra = rich.get(identifier, {})
            archive = path / "rcaeval/arrays" / Path(case["npz_file"]).name
            with np.load(archive, allow_pickle=False) as data:
                mat, n = data["data"], int(data["pre_len"][0])
                series = {str(c): (mat[:n, i].astype(float).tolist(), mat[n:, i].astype(float).tolist())
                          for i, c in enumerate(data["cols"].tolist())}
            predictions = {}
            for name, config in policies.items():
                start = process_time()
                result = rank_causal_case(
                    candidates=case["candidate_services"], series_by_column=series,
                    log_summary=case.get("log_summary"), trace_summary=case.get("trace_summary"),
                    log_v2=extra.get("log_v2"), trace_v2=extra.get("trace_v2"), config=config,
                )
                predictions[name] = {k: result[k] for k in ("ranking", "confidence", "abstain")}
                predictions[name]["cpu_s"] = process_time() - start
            stream.write(json.dumps({"id": identifier, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                                     "predictions": predictions}, allow_nan=False) + "\n")


def score(root: Path, out: Path) -> list[dict]:
    predictions = records(out)
    truth = records(root / "rcaeval/rcaeval_heldout_answers.jsonl")
    answers = {a["anon_id"]: a for a in truth}
    if len(truth) != len(answers) or len(predictions) != len(truth) or {p["id"] for p in predictions} != answers.keys():
        raise ValueError("unmatched roster")
    rows = []
    for row in predictions:
        answer = answers[row["id"]]
        for method, arm in row["predictions"].items():
            rank = arm["ranking"]
            target = answer["root_cause_service"]
            rows.append({"arm": method, "dataset": answer["dataset"], "id": row["id"],
                         "rank": rank.index(target) + 1 if target in rank else None,
                         "confidence": arm["confidence"], "abstain": arm["abstain"], "cpu_s": arm["cpu_s"]})
    return rows


if __name__ == "__main__":
    root, output = map(Path, sys.argv[1:])
    predict(root, output)
    print(json.dumps(score(root, output), allow_nan=False))
