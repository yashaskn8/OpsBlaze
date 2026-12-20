"""Test native launcher composition without touching an installed service."""

import pytest

from scripts.check_native_services import SERVICE_COMMANDS
from scripts.titan_systemd import TITAN_ROLES, render_dropin


def test_every_python_service_has_a_local_only_launcher():
    assert set(TITAN_ROLES) == {name for name, (_, envfile, _) in SERVICE_COMMANDS.items() if envfile}
    for name in TITAN_ROLES:
        lines = render_dropin(name).splitlines()
        assert lines[:2] == ["[Service]", "ExecStart="]
        assert lines[2].startswith("ExecStart=/usr/bin/env OPSBLAZE_INFERENCE_MODE=local_only ")
        assert "/srv/opsblaze/.venv/bin/python -I -B -u -m " in lines[2]
        assert lines[3] == "UnsetEnvironment=OPENAI_API_KEY OPENAI_BASE_URL OPENAI_ORG_ID OPENAI_PROJECT_ID"
        assert len(lines) == 4


def test_api_uses_the_factory_and_retains_loopback_binding():
    assert render_dropin("opsblaze-api.service").splitlines()[2].endswith(
        "-m uvicorn backend.titan_api:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers")


@pytest.mark.parametrize("name", [
    "opsblaze-temporal-community.service", "opsblaze-maintenance.timer", "custom.service",
])
def test_non_python_or_unknown_roles_are_refused(name):
    with pytest.raises(ValueError, match="not a TITAN Python service"):
        render_dropin(name)


def test_loopback_only_policy_is_explicit_for_every_titan_role():
    for name in TITAN_ROLES:
        base = render_dropin(name)
        assert "IPAddress" not in base
        assert render_dropin(name, loopback_only=True) == (
            base + "IPAddressAllow=\nIPAddressAllow=localhost\nIPAddressDeny=any\n")
