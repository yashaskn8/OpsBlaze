"""Server-owned registry of authorized read-only operational observation targets.

Never accepts URLs or endpoints from HTTP incident payloads, models, or untrusted input.
Loaded strictly from `OPSBLAZE_OPERATIONAL_TARGETS_FILE` (bounded <= 64 KiB JSON).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from backend.settings import get_settings

MAX_REGISTRY_BYTES = 64 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_CACHE_KEY: tuple[str, int] | None = None
_CACHE_TARGETS: dict[tuple[str, str], OperationalTargetConfig] = {}


@dataclass(frozen=True)
class OperationalTargetConfig:
    tenant_id: str
    target_id: str
    service_archetype: str
    health_endpoints: dict[str, str]
    dependencies: tuple[tuple[str, str], ...]
    postgres_service: str | None = None
    config_endpoint: str | None = None
    resources_endpoint: str | None = None
    logs_endpoint: str | None = None


def _validate_endpoint_url(url: str, *, environment: str) -> str:
    if not isinstance(url, str) or not 1 <= len(url) <= 512:
        raise ValueError("operational target endpoint URL out of bounds")
    parsed = urlparse(url)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("operational target URL must not contain credentials, query, or fragment")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("operational target URL missing host")
    if parsed.scheme == "http":
        if environment != "development" or host not in _LOOPBACK_HOSTS:
            raise ValueError("plain HTTP operational target endpoints are restricted to development loopback")
    elif parsed.scheme != "https":
        raise ValueError("operational target endpoint scheme must be https (or loopback http in development)")
    return url


def _parse_registry(raw: bytes, *, environment: str) -> dict[tuple[str, str], OperationalTargetConfig]:
    if len(raw) > MAX_REGISTRY_BYTES:
        raise ValueError("operational target registry exceeds 64 KiB")
    doc = json.loads(raw.decode("utf-8"))
    if not isinstance(doc, dict) or not isinstance(doc.get("targets"), list):
        raise ValueError("operational target registry must contain a targets list")
    parsed: dict[tuple[str, str], OperationalTargetConfig] = {}
    for entry in doc["targets"][:64]:
        if not isinstance(entry, dict):
            raise ValueError("invalid operational target entry")
        tenant_id = str(entry.get("tenant_id", "")).strip()
        target_id = str(entry.get("target_id", "")).strip()
        archetype = str(entry.get("service_archetype", "generic")).strip()[:64] or "generic"
        if not tenant_id or not target_id or len(tenant_id) > 64 or len(target_id) > 256:
            raise ValueError("invalid tenant_id or target_id in operational target registry")
        raw_health = entry.get("health_endpoints") or {}
        if not isinstance(raw_health, dict) or not raw_health:
            raise ValueError("operational target requires at least one health_endpoint")
        health_endpoints = {
            str(svc).strip()[:128]: _validate_endpoint_url(str(u), environment=environment)
            for svc, u in raw_health.items()
            if str(svc).strip()
        }
        raw_deps = entry.get("dependencies") or []
        deps: list[tuple[str, str]] = []
        for edge in raw_deps:
            if isinstance(edge, (list, tuple)) and len(edge) == 2:
                a, b = str(edge[0]).strip(), str(edge[1]).strip()
                if a and b and a != b:
                    deps.append((a, b))
        pg_svc = str(entry["postgres_service"]).strip()[:128] if entry.get("postgres_service") else None
        cfg_ep = _validate_endpoint_url(str(entry["config_endpoint"]), environment=environment) if entry.get("config_endpoint") else None
        res_ep = _validate_endpoint_url(str(entry["resources_endpoint"]), environment=environment) if entry.get("resources_endpoint") else None
        log_ep = _validate_endpoint_url(str(entry["logs_endpoint"]), environment=environment) if entry.get("logs_endpoint") else None
        parsed[(tenant_id, target_id)] = OperationalTargetConfig(
            tenant_id=tenant_id,
            target_id=target_id,
            service_archetype=archetype,
            health_endpoints=health_endpoints,
            dependencies=tuple(sorted(set(deps))),
            postgres_service=pg_svc,
            config_endpoint=cfg_ep,
            resources_endpoint=res_ep,
            logs_endpoint=log_ep,
        )
    return parsed


def get_operational_target(tenant_id: str, target_id: str) -> OperationalTargetConfig | None:
    """Return the server-configured read-only operational target for (tenant_id, target_id), or None."""
    global _CACHE_KEY, _CACHE_TARGETS
    reg_path_str = os.environ.get("OPSBLAZE_OPERATIONAL_TARGETS_FILE", "").strip()
    if not reg_path_str:
        return None
    path = Path(reg_path_str)
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path.resolve()), st.st_mtime_ns)
    if _CACHE_KEY != key:
        try:
            raw = path.read_bytes()
            _CACHE_TARGETS = _parse_registry(raw, environment=get_settings().environment)
            _CACHE_KEY = key
        except (OSError, ValueError, json.JSONDecodeError):
            return None
    return _CACHE_TARGETS.get((tenant_id, target_id))


def clear_operational_target_cache() -> None:
    global _CACHE_KEY, _CACHE_TARGETS
    _CACHE_KEY = None
    _CACHE_TARGETS = {}
