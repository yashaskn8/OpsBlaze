"""Smoke-test the installed native Linux candidate, not a source-tree import."""

import asyncio
import importlib.metadata
import json
import re
import sys
from pathlib import Path

# Check the exact installed closure, not just absence of one SDK. The lock's
# review remains authoritative for whether a newly added distribution is allowed.
FORBIDDEN = {"openai", "anthropic", "litellm", "langchain", "llama-index",
             "transformers", "sentence-transformers", "tiktoken", "google-genai"}
PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", re.MULTILINE)
def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def check_dependencies(lock):
    pins = {normalized(name): version for name, version in
            PIN.findall(lock.read_text(encoding="utf-8"))}
    installed = {normalized(dist.metadata["Name"]): dist.version for dist in importlib.metadata.distributions()}
    expected = {**pins, "opsblaze": installed.get("opsblaze")}
    unexpected = set(installed) - set(expected) - {"pip"}
    if (not pins or FORBIDDEN.intersection(installed) or unexpected
            or any(installed.get(name) != version or version is None for name, version in expected.items())):
        raise ValueError("installed TITAN dependencies differ from the reviewed lock")
    return len(pins)


async def smoke():
    import httpx
    import sklearn
    from sklearn.linear_model import LogisticRegression

    from backend.release_profile import COMMUNITY_PROFILE
    from backend.settings import get_settings
    from backend.titan_api import create_app

    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://installed-test") as client:
        health = await client.get("/healthz")
        health.raise_for_status()
        release = await client.get("/release-profile")
        release.raise_for_status()
    profile = release.json()
    if (health.json() != {"status": "ok"} or get_settings().ai_advisory_enabled
            or profile["profile"] != COMMUNITY_PROFILE or profile["effect_scope"] != "simulator_only"
            or profile["live_policy_promotion"] is not False):
        raise ValueError("candidate widened effect or inference authority")
    fit = LogisticRegression(random_state=0).fit([[0], [0.1], [0.9], [1]], [0, 0, 1, 1])
    if fit.predict([[0], [1]]).tolist() != [0, 1]:
        raise ValueError("local ML smoke failed")
    return sklearn.__version__


def main():
    lock = Path(sys.argv[1])
    count = check_dependencies(lock)
    attempts = []

    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            attempts.append(event)
            raise RuntimeError("network requests are prohibited in the package smoke")

    sys.addaudithook(offline)
    version = asyncio.run(smoke())
    if attempts:
        raise RuntimeError("network was attempted during the package smoke")
    print(json.dumps({"locked_dependencies": count, "sklearn": version, "network_attempts": len(attempts),
                      "scope": "INSTALLED_LOCAL_ONLY_SMOKE_NOT_PRODUCTION_QUALIFICATION"}))


if __name__ == "__main__":
    main()
