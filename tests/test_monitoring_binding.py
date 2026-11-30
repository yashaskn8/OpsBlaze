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
