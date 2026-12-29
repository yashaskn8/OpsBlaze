"""Verify a Windows wheel in an isolated, credential-free environment. Run with -I."""

import importlib.metadata
import importlib.util
import json
import os
import sys
import time
from pathlib import Path


def main() -> None:
    if not sys.flags.isolated or Path(".env").exists() or any(
        name.startswith(("OPSBLAZE_", "OPENAI_", "ANTHROPIC_", "CODEX", "MCP", "AZURE_"))
        for name in os.environ
    ):
        raise RuntimeError("use a clean process with -I, no host/provider settings and no .env")
    forbidden = ("openai", "anthropic", "codex", "mcp", "a2a")
    if any(importlib.util.find_spec(name) for name in forbidden):
        raise RuntimeError("optional integration present in the runtime")
    os.environ.update(OPSBLAZE_INFERENCE_MODE="local_only", OPSBLAZE_AI_ADVISORY_ENABLED="false")
    attempts = []
    loopback = []
    version_checks = []
    command = str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe")

    def restrict(event: str, _args: tuple) -> None:
        # The Windows asyncio event loop wakes itself using a loopback socket pair.
        if event == "socket.connect" and _args[1][0] in ("127.0.0.1", "::1"):
            loopback.append(event)
            return
        # CPython 3.12 platform.win32_ver uses this local OS version query.
        if (event == "subprocess.Popen" and str(_args[0]).casefold() == command.casefold()
                and str(_args[1]).casefold() == f'{command} /c "ver"'.casefold()):
            version_checks.append("Windows version")
            return
        if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.startfile"}:
            attempts.append(event)
            raise RuntimeError("external operation during wheel replay")

    sys.addaudithook(restrict)
    import backend
    from fastapi.testclient import TestClient

    from backend.agent_ablation_audit import run_agent_ablation_study
    from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
    from backend.api import app
    from backend.settings import get_settings

    if not Path(backend.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError("application did not load from installed environment")
    settings = get_settings()
    if settings.effect_adapter != "simulator" or settings.ai_advisory_enabled or settings.inference_mode != "local_only":
        raise RuntimeError("unexpected execution profile")
    with TestClient(app) as client:
        response = client.get("/healthz")
        if response.status_code != 200 or response.json() != {"status": "ok"}:
            raise RuntimeError("API did not start")
    start = time.process_time()
    replay = run_agent_ablation_study()
    elapsed = time.process_time() - start
    if attempts or any(name in sys.modules for name in forbidden):
        raise RuntimeError("runtime independence check failed")
    print(json.dumps({
        "http": response.status_code, "provider_packages_absent": forbidden,
        "installed": {d.name: d.version for d in importlib.metadata.distributions()},
        "roles": sorted(ALL_ANALYTICAL_AGENT_CONTRACTS), "blocked_attempts": attempts,
        "os_version_queries": version_checks,
        "loopback_connections": len(loopback),
        "ablation_cpu_s": elapsed, "ablation": replay, "profile": settings.inference_mode,
        "effect_adapter": settings.effect_adapter, "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
