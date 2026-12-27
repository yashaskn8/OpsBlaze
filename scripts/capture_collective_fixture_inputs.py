"""Fingerprint the same authored input and the distinct post-schema materializations.

Run this script with target runtime at the front of PYTHONPATH, without invoking
any agent or reading fixture expectations. Two files must still be joined by case.
"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from backend.evaluation.banking_reference_env import (
    BANKING_ASSET_CRITICALITY,
    banking_pinned_graph,
    build_banking_qualification_fixtures,
)
from scripts.qualify_omega_xiii_agents import FIXED_TIME, TENANT


def sha(x):
    return hashlib.sha256(
        json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def capture():
    adapter = TypeAdapter(Any)
    rows = {}
    for f in build_banking_qualification_fixtures(tenant=TENANT, until=FIXED_TIME):
        inputs = {
            "tenant": TENANT,
            "until": FIXED_TIME,
            "graph": banking_pinned_graph(TENANT),
            "events": f.events,
            "api_observations": f.api_observations,
            "data_observations": f.data_observations,
            "financial_transactions": f.financial_transactions,
            "cloud_configs": f.cloud_configs,
            "service_accounts": f.service_accounts,
            "freshness_report": f.freshness_report,
            "asset_criticality": BANKING_ASSET_CRITICALITY,
        }
        full = adapter.dump_python(inputs, mode="json")
        authored = adapter.dump_python(inputs, mode="json", exclude_unset=True)
        rows[f.scenario_id] = {
            "explicit": sha(authored),
            "all": sha(full),
            "full_by_channel": {k: sha(v) for k, v in full.items()},
            "explicit_by_channel": {k: sha(v) for k, v in authored.items()},
        }
    if len(rows) != 14:
        raise ValueError("unexpected controlled fixture roster")
    out = {
        "fixture_source_git_blob": subprocess.check_output(
            ["git", "rev-parse", "HEAD:backend/evaluation/banking_reference_env.py"],
            text=True,
        ).strip(),
        "backend_git_tree": subprocess.check_output(
            ["git", "rev-parse", "HEAD:backend"], text=True
        ).strip(),
        "cases": rows,
    }
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    a = p.parse_args()
    with a.out.open("x") as fh:
        json.dump(capture(), fh, sort_keys=True, indent=2, allow_nan=False)
        fh.write("\n")
