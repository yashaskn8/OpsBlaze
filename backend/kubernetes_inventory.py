"""Opt-in, read-only Kubernetes workload inventory for an operator-owned namespace.

No agent-provided URLs, raw pod specs, logs, secrets, exec or mutation API.
A page with a continuation token is explicitly incomplete.
"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
import re
import ssl
from urllib.parse import urlsplit

import httpx

from backend.prometheus_alerts import strict_json_loads

MAX_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 100
NAME = re.compile(r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?\Z")


def _name(value, limit=253):
    if not isinstance(value, str) or len(value) > limit or not NAME.fullmatch(value):
        raise ValueError("invalid Kubernetes resource identity")
    return value


def endpoint(base_url: str, namespace: str) -> str:
    _name(namespace, 63)
    if "." in namespace:
        raise ValueError("invalid namespace")
    u = urlsplit(base_url)
    if (u.scheme != "https" or not u.hostname or u.username is not None
            or u.password is not None or u.path not in ("", "/") or u.query
            or u.fragment or "\\" in base_url or any(c.isspace() or ord(c) < 32 for c in base_url)):
        raise ValueError("a trusted HTTPS API server origin is required")
    return f"{base_url.rstrip('/')}/apis/apps/v1/namespaces/{namespace}/deployments"


def _count(value):
    if type(value) is not int or not 0 <= value <= 1_000_000:
        raise ValueError("invalid replica count")
    return value


def normalize(payload, namespace: str) -> dict:
    if not isinstance(payload, dict) or payload.get("kind") != "DeploymentList" or payload.get("apiVersion") != "apps/v1":
        raise ValueError("invalid deployment list")
    metadata = payload.get("metadata")
    items = payload.get("items")
    if not isinstance(metadata, dict) or not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError("invalid or oversized inventory")
    version = metadata.get("resourceVersion")
    continuation = metadata.get("continue", "")
    if (not isinstance(version, str) or not 1 <= len(version) <= 128
            or not version.isascii() or not version.isprintable() or not isinstance(continuation, str)):
        raise ValueError("invalid inventory metadata")
    rows = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid deployment")
        meta, spec, status = item.get("metadata"), item.get("spec"), item.get("status")
        if not all(isinstance(v, dict) for v in (meta, spec, status)):
            raise ValueError("invalid deployment fields")
        name = _name(meta.get("name"))
        if meta.get("namespace") != namespace or name in seen:
            raise ValueError("namespace mismatch or duplicate deployment")
        seen.add(name)
        desired = _count(spec.get("replicas", 1))
        available = _count(status.get("availableReplicas", 0))
        generation = _count(meta.get("generation"))
        observed = _count(status.get("observedGeneration", 0))
        state = ("UNKNOWN" if observed != generation else
                 "DEGRADED" if available < desired else "AVAILABLE")
        rows.append({"name": name, "desired": desired, "available": available,
                     "generation": generation, "observed_generation": observed, "state": state})
    return {"schema_version": 1, "source": "kubernetes_deployments",
            "namespace": namespace, "resource_version": version,
            "complete": not continuation, "deployments": sorted(rows, key=lambda r: r["name"])}


async def collect(base_url: str, namespace: str, *, token: str, ca_file: str | None = None) -> dict:
    url = endpoint(base_url, namespace)
    if not token or len(token) > 8192 or not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token):
        raise ValueError("invalid service account credential")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
               "Accept-Encoding": "identity"}
    context = ssl.create_default_context(cafile=ca_file)
    async with asyncio.timeout(15):
        async with httpx.AsyncClient(verify=context, timeout=5, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, params={"limit": MAX_ITEMS}, headers=headers) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("compressed response unsupported")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise ValueError("inventory response exceeds size limit")
                    body.extend(chunk)
    result = normalize(strict_json_loads(body), namespace)
    result["observed_at"] = datetime.now(timezone.utc).isoformat()
    return result


def main():
    parser = argparse.ArgumentParser(description="Collect one redacted Kubernetes deployment inventory")
    parser.add_argument("--api-server", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--ca-file")
    args = parser.parse_args()
    try:
        result = asyncio.run(collect(args.api_server, args.namespace,
                                     token=os.environ.get("OPSBLAZE_KUBERNETES_TOKEN", ""),
                                     ca_file=args.ca_file))
    except (ValueError, OSError, TimeoutError, httpx.HTTPError):
        parser.exit(1, "Kubernetes inventory unavailable\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
