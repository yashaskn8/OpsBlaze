"""V2 optional provider counters keep wire-compatible legacy absent fields."""
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from backend.security_ingest import (
    SecurityEventV2,
    canonical,
    decode,
    event_domain,
    verify,
)

NOW=datetime(2026,1,2,3,4,tzinfo=UTC)
GOLDEN=b'{"action":"flow","asset":"svc","connections":1,"event_id":"evt","kind":"network","observed":"2026-01-02T03:04:00Z","outcome":"unknown","peer":"peer","source":"sec","tenant":"lab","version":2}'


def event(**fields):
    data={"version":2,"tenant":"lab","source":"sec","event_id":"evt","asset":"svc","kind":"network",
          "action":"flow","outcome":"unknown","peer":"peer","connections":1,"observed":NOW}
    return SecurityEventV2(**{**data,**fields})


def test_existing_v2_wire_bytes_and_signature_unchanged_without_new_fields():
    key=Ed25519PrivateKey.from_private_bytes(bytes(range(1,33)))  # test-only, deterministic
    enrollment={"tenant":"lab","source":"sec","kind":"network","assets":frozenset({"svc"}),"public_key":key.public_key().public_bytes_raw()}
    old_sig=key.sign(event_domain(2)+GOLDEN)
    assert canonical(event())==GOLDEN
    assert verify(GOLDEN,old_sig,enrollment)==event()
    line=old_sig.hex().encode()+b" "+GOLDEN
    assert decode(line,enrollment,NOW)["evt"][1]==GOLDEN
    fresh=event(connections=None,packets_per_second=6500,bytes_dropped=2048)
    body=canonical(fresh)
    assert b'"packets_per_second":6500' in body and b'"bytes_dropped":2048' in body
    assert b'"connections"' not in body and b'"bytes_sent"' not in body
    assert verify(body,key.sign(event_domain(2)+body),enrollment)==fresh


@pytest.mark.parametrize("value",[True,"10",-1,2**54,1.5])
@pytest.mark.parametrize("field",["packets_per_second","bytes_dropped"])
def test_provider_measurements_require_bounded_exact_network_count(field,value):
    with pytest.raises(ValidationError):
        event(**{field:value})
    with pytest.raises(ValidationError,match="unexpected network mitigation"):
        event(kind="metric",action="degradation",**{field:10})
