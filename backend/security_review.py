"""Independent, read-only analyst adjudication of exact signed observations."""

import hashlib
from datetime import datetime

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field

from backend.security_ingest import Identifier, canonical


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    tenant: Identifier
    reviewer: Identifier
    observation_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    issued: int
    expires: int


def confirmed(events, *, tenant, until: datetime, key, pin, body, signature):
    """Pins must come from the tenant's independent analyst trust configuration."""
    if len(body) > 2048 or len(signature) != 64 or hashlib.sha256(key).hexdigest() != pin:
        raise ValueError("invalid review material")
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, b"opsblaze-confirmed-v1\x00" + body)
    except InvalidSignature:
        raise ValueError("invalid analyst signature") from None
    review = Confirmation.model_validate_json(body)
    now = int(until.timestamp())
    if (review.model_dump_json().encode() != body or review.tenant != tenant
            or not review.issued <= now < review.expires <= review.issued + 3600):
        raise ValueError("review outside scope")
    for event in events:
        if (event.tenant == tenant and event.observed.timestamp() <= review.issued
                and hashlib.sha256(canonical(event)).hexdigest() == review.observation_sha256):
            return event, review.reviewer
    raise ValueError("missing reviewed evidence")
