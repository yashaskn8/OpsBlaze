"""Validate the tenant/source/configuration binding without network access."""

import re

from backend.monitoring_projection import identifier, snapshot_digest

DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def config_pin(config):
    if not isinstance(config, dict):
        raise ValueError("invalid monitoring configuration")
    identifier(config.get("source_id"))
    return snapshot_digest(config)


def require_binding(binding, tenant, source, pin):
    identifier(tenant)
    identifier(source)
    if (not isinstance(pin, str) or not DIGEST.fullmatch(pin)
            or binding is None or binding.tenant_id != tenant or binding.source_id != source
            or binding.enabled is not True or binding.config_sha256 != pin):
        raise ValueError("monitoring source not approved for tenant and configuration")


def require_observation_config(observation, pin):
    evidence = observation.get("service_evidence") if isinstance(observation, dict) else None
    if (not isinstance(pin, str) or not DIGEST.fullmatch(pin)
            or not isinstance(evidence, dict) or evidence.get("config_sha256") != pin):
        raise ValueError("observation configuration does not match approved configuration")
