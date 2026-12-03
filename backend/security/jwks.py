"""Bounded runtime retrieval of administrator-pinned public signing keys."""

import base64
import json
import ssl
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientError

MAX_JWKS_BYTES = 256 * 1024
MAX_KEYS = 50


def _unique_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate signing metadata key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("invalid signing metadata number")


def _unsigned_int(value, max_length):
    if not isinstance(value, str) or not 1 <= len(value) <= max_length:
        raise ValueError("invalid public key encoding")
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if not raw or raw[0] == 0 or base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
        raise ValueError("noncanonical public key encoding")
    return int.from_bytes(raw, "big")


def validated_signing_set(document):
    keys = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(keys, list) or not 1 <= len(keys) <= MAX_KEYS:
        raise ValueError("invalid signing key set size")
    accepted = []
    seen = set()
    for key in keys:
        if not isinstance(key, dict):
            raise ValueError("invalid signing key record")
        if key.get("kty") != "RSA" or key.get("use", "sig") != "sig" or key.get("alg", "RS256") != "RS256":
            continue
        kid = key.get("kid")
        if (not isinstance(kid, str) or not 1 <= len(kid) <= 128 or not kid.isascii()
                or any(not 33 <= ord(c) <= 126 for c in kid) or kid in seen):
            raise ValueError("invalid or duplicate signing key identity")
        if any(field in key for field in ("d", "p", "q", "dp", "dq", "qi", "oth")):
            raise ValueError("public signing keys required")
        if "key_ops" in key and key["key_ops"] != ["verify"]:
            raise ValueError("signing key must permit verification only")
        modulus = _unsigned_int(key.get("n"), 1366)
        exponent = _unsigned_int(key.get("e"), 8)
        if not 2048 <= modulus.bit_length() <= 8192 or modulus % 2 != 1 or exponent != 65537:
            raise ValueError("unsupported RSA public key parameters")
        seen.add(kid)
        accepted.append({"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid,
                         "n": key["n"], "e": key["e"]})
    if not accepted:
        raise ValueError("no supported public signing keys")
    return {"keys": accepted}


def retrieve_signing_set(client, url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("HTTPS signing endpoint required")
    with client.stream("GET", url, headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                       follow_redirects=False) as response:
        if response.status_code != 200 or response.headers.get("content-encoding", "identity").lower() != "identity":
            raise ValueError("invalid signing endpoint response")
        body = bytearray()
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > MAX_JWKS_BYTES:
                raise ValueError("signing key set exceeds size limit")
            body.extend(chunk)
    try:
        document = json.loads(body, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except RecursionError as exc:
        raise ValueError("invalid signing metadata nesting") from exc
    return validated_signing_set(document)


class BoundedJWKClient(PyJWKClient):
    """Retain PyJWT's expiring cache and rotation semantics; constrain wire retrieval."""

    def __init__(self, uri, *args, ca_file=None, **kwargs):
        super().__init__(uri, *args, **kwargs)
        self._ca_file = ca_file

    def fetch_data(self):
        try:
            verify = True
            if self._ca_file:
                ca_path = Path(self._ca_file)
                if not ca_path.is_file():
                    raise ValueError("pinned OIDC CA bundle not found")
                verify = ssl.create_default_context(cafile=str(ca_path))
            with httpx.Client(timeout=self.timeout, verify=verify, trust_env=False, follow_redirects=False) as client:
                data = retrieve_signing_set(client, self.uri)
        except (ValueError, TypeError, OverflowError, OSError, httpx.HTTPError, ssl.SSLError) as exc:
            raise PyJWKClientError("unable to retrieve validated public signing keys") from exc
        if self.jwk_set_cache is not None:
            self.jwk_set_cache.put(data)
        return data
