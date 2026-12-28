from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.auth import Principal, get_principal


@pytest.mark.asyncio
async def test_broken_revocation_read_transaction_does_not_yield_a_principal(monkeypatch):
    settings=SimpleNamespace(environment="production",oidc_issuer="https://issuer.test",
                             oidc_jwks_url="https://issuer.test/keys",oidc_audience="unit")
    actor=Principal("tenant","fixture",frozenset({"viewer"}))
    monkeypatch.setattr("backend.auth.verify_bearer",lambda *_:actor)
    session=AsyncMock()
    session.get.return_value=None
    session.rollback.side_effect=RuntimeError("synthetic_driver_failure")
    with pytest.raises(HTTPException) as err:
        await get_principal(None,None,"Bearer fixture",settings,session)
    assert err.value.status_code==503 and err.value.detail=="identity revocation store unavailable"
    session.get.assert_awaited_once()
    session.rollback.assert_awaited_once()
