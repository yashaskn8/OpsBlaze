from types import SimpleNamespace

import pytest

from backend.monitoring_binding import config_pin, require_binding


def test_pin_is_canonical_and_binds_configuration():
    config = {"source_id": "monitor", "base_url": "https://monitor.example", "services": {"a": {}}}
    assert config_pin(config) == config_pin(dict(reversed(list(config.items()))))
    assert config_pin(config) != config_pin({**config, "base_url": "https://other.example"})


@pytest.mark.parametrize("config", [None, {}, {"source_id": "../other"}, {"source_id": True}])
def test_invalid_configuration(config):
    with pytest.raises(ValueError):
        config_pin(config)


def binding(**changes):
    return SimpleNamespace(**{"tenant_id": "tenant", "source_id": "monitor",
                              "enabled": True, "config_sha256": "a" * 64, **changes})


def test_approved_source():
    require_binding(binding(), "tenant", "monitor", "a" * 64)


@pytest.mark.parametrize("record,tenant,source,pin", [
    (None, "tenant", "monitor", "a" * 64),
    (binding(enabled=False), "tenant", "monitor", "a" * 64),
    (binding(enabled=1), "tenant", "monitor", "a" * 64),
    (binding(), "other", "monitor", "a" * 64),
    (binding(), "tenant", "other", "a" * 64),
    (binding(), "tenant", "monitor", "b" * 64),
    (binding(), "tenant", "monitor", "bad"),
    (binding(), "../tenant", "monitor", "a" * 64),
])
def test_unapproved_source(record, tenant, source, pin):
    with pytest.raises(ValueError, match="invalid monitoring identifier|not approved"):
        require_binding(record, tenant, source, pin)


@pytest.mark.parametrize("evidence", [None, {}, {"config_sha256": "b" * 64}, {"config_sha256": True}])
def test_collected_config_must_match_approved_pin(evidence):
    from backend.monitoring_binding import require_observation_config

    with pytest.raises(ValueError, match="does not match approved"):
        require_observation_config({"service_evidence": evidence}, "a" * 64)


def test_matching_collected_config():
    from backend.monitoring_binding import require_observation_config

    require_observation_config({"service_evidence": {"config_sha256": "a" * 64}}, "a" * 64)
