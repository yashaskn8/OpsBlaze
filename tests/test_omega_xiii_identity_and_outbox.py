"""Offline control-plane tests: no signed tokens, remote IdP, worker effects or external services."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.auth import Principal, configured_identity, get_principal, local_reviewer


@pytest.mark.parametrize("field",["oidc_issuer","oidc_jwks_url"])
@pytest.mark.parametrize("suffix",["?","#","/%2E/child","/bad\tpath","/segment;extra/child"])
def test_identity_config_rejects_ambiguous_paths_before_discovery(field,suffix):
    cfg=SimpleNamespace(oidc_issuer="https://issuer.test",oidc_jwks_url="https://issuer.test/keys",oidc_audience="service")
    setattr(cfg,field,getattr(cfg,field)+suffix)
    assert not configured_identity(cfg)


def test_zero_port_is_not_default_https_port():
    cfg=SimpleNamespace(oidc_issuer="https://issuer.test:0",oidc_jwks_url="https://issuer.test:443/keys",oidc_audience="service")
    assert not configured_identity(cfg)


@pytest.mark.asyncio
async def test_unrepresentable_development_credentials_are_denied_without_server_error():
    cfg=SimpleNamespace(environment="development",local_token="unit-operator",review_token="unit-review")
    with pytest.raises(HTTPException) as err:
        await get_principal("tenant","café",None,cfg,None)
    assert err.value.status_code == 401
    actor=Principal("tenant","unit",frozenset({"operator"}))
    with pytest.raises(HTTPException) as err:
        local_reviewer(actor,"café",cfg)
    assert err.value.status_code == 403


@pytest.mark.asyncio
async def test_outbox_ack_requires_tenant_and_still_current_claim(sessions_fixture):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.workers.outbox import acknowledge_claim, claim_intent

    async with sessions_fixture() as session:
        await admit_incident(session, "tenant-a", "unit-ack-fence", IncidentCreate(target_id="unit-service"))
    claim = await claim_intent(sessions_fixture, tenant_filter="tenant-a")
    assert claim is not None
    assert not await acknowledge_claim(sessions_fixture,(claim[0],"tenant-b",*claim[2:]))
    assert await acknowledge_claim(sessions_fixture,claim)
    assert not await acknowledge_claim(sessions_fixture,claim)
