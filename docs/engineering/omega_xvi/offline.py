"""Run from repository root in a clean ML + development environment with python -I."""

import hashlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from time import perf_counter


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(out: Path) -> None:
    if not sys.flags.isolated or any(
        importlib.util.find_spec(name) for name in ("openai", "mcp", "codex")
    ):
        raise RuntimeError(
            "use an isolated interpreter with no provider SDK or MCP package"
        )
    if Path(".env").exists() or any(
        name.startswith(("OPENAI_", "ANTHROPIC_", "CODEX_", "MCP_", "OPSBLAZE_"))
        for name in os.environ
    ):
        raise RuntimeError(
            "clear provider, host and application settings before the local proof"
        )
    out.mkdir(parents=True, exist_ok=False)
    sys.path.insert(0, str(Path.cwd()))
    os.environ.update(
        OPSBLAZE_INFERENCE_MODE="local_only", OPSBLAZE_AI_ADVISORY_ENABLED="false"
    )
    attempted = []

    def local_connections(event: str, args: tuple) -> None:
        if (
            event == "socket.connect"
            and args[0].family in {socket.AF_INET, socket.AF_INET6}
            and args[1][0] not in ("::1", "127.0.0.1")
        ):
            attempted.append(event)
            raise RuntimeError("nonlocal connection during offline evaluation")

    sys.addaudithook(local_connections)
    from fastapi.testclient import TestClient

    from backend.agent_ablation_audit import run_agent_ablation_study
    from backend.api import app
    from backend.settings import get_settings
    from scripts.qualify_omega_xv_collaboration_paths import main as paths
    from scripts.replay_collective_truth_independent import run
    from scripts.score_collective_runtime_matrix import score

    settings = get_settings()
    if (
        settings.ai_advisory_enabled
        or settings.inference_mode != "local_only"
        or settings.effect_adapter != "simulator"
    ):
        raise RuntimeError("wrong runtime profile")
    with TestClient(app) as client:
        health = client.get("/healthz")
        if health.status_code != 200 or health.json() != {"status": "ok"}:
            raise RuntimeError("API health failed")
    paths(out / "paths")
    start = perf_counter()
    ablation = run_agent_ablation_study()
    (out / "ablation.json").write_text(json.dumps(ablation, indent=2))
    base, candidate = out / "reference.jsonl", out / "candidate.jsonl"
    run("reference", base)
    run("candidate", candidate)
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    rca = out / "archived-rca.json"
    rca.write_bytes(
        subprocess.check_output(
            [
                "git",
                "show",
                "d495903:docs/engineering/OMEGA_XV_EXPOSED_RCA_FUSION_ABLATION.json",
            ]
        )
    )
    results = score(base, digest(base), candidate, digest(candidate), rca, source)
    # The XV scorer hardcodes its historical reference revision. Both arms above
    # are new executions at the same HEAD. Publish only the measured fields.
    collective = results["COLLECTIVE_INTELLIGENCE_EVALUATION"]
    if attempted or any(name in sys.modules for name in ("openai", "mcp", "codex")):
        raise RuntimeError("offline boundary violated")
    receipt = {
        "source": source,
        "health": health.json(),
        "http": health.status_code,
        "profile": settings.inference_mode,
        "effect_adapter": settings.effect_adapter,
        "nonlocal_python_socket_connect_attempts": len(attempted),
        "absent_packages": ["openai", "mcp", "codex"],
        "controlled_evaluation_seconds": perf_counter() - start,
        "collective": {
            key: collective[key]
            for key in (
                "reference_predictions_sha256",
                "candidate_predictions_sha256",
                "input_matching",
                "matched_arms",
                "case_level_review",
            )
        },
        "limits": "The audit hook covers Python socket.connect in this process. Git reads only local objects. No claim of OS network isolation.",
    }
    (out / "receipt.json").write_text(json.dumps(receipt, indent=2, allow_nan=False))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
