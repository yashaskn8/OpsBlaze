import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from backend.security.jwks import (
    MAX_JWKS_BYTES,
    BoundedJWKClient,
    retrieve_signing_set,
    validated_signing_set,
)

URL = 'https://idp.example.test/jwks'


@pytest.fixture(scope='module')
def signing_keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]


def public_record(key, kid='fixture-1'):
    return {**RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), 'kid': kid, 'alg': 'RS256', 'use': 'sig'}


def test_validated_key_rotation_and_real_signatures(monkeypatch, signing_keys):
    original_client = httpx.Client
    current = [0]
    requests = []

    def handler(request):
        requests.append(str(request.url))
        assert request.headers['accept-encoding'] == 'identity'
        index = current[0]
        return httpx.Response(200, json={'keys': [public_record(signing_keys[index], f'key-{index}')]})

    monkeypatch.setattr('backend.security.jwks.httpx.Client', lambda **kwargs: original_client(
        transport=httpx.MockTransport(handler), **kwargs))
    client = BoundedJWKClient(URL, timeout=5, lifespan=300)
    for index in range(2):
        current[0] = index
        token = jwt.encode({'sub': 'fixture', 'exp': int(time.time()) + 60}, signing_keys[index],
                           algorithm='RS256', headers={'kid': f'key-{index}'})
        key = client.get_signing_key_from_jwt(token).key
        assert jwt.decode(token, key, algorithms=['RS256'])['sub'] == 'fixture'
    assert requests == [URL, URL]


@pytest.mark.parametrize('change', [
    {'kid': ''}, {'n': 'AQ'}, {'e': 'Aw'}, {'d': 'AQ'}, {'key_ops': ['sign']}, {'n': '='},
])
def test_invalid_key_parameters_rejected(signing_keys, change):
    with pytest.raises(ValueError):
        validated_signing_set({'keys': [{**public_record(signing_keys[0]), **change}]})


def test_duplicate_and_excessive_key_sets_rejected(signing_keys):
    key = public_record(signing_keys[0])
    for keys in ([key, key], [key] * 51, []):
        with pytest.raises(ValueError):
            validated_signing_set({'keys': keys})


@pytest.mark.parametrize('status,headers,body', [
    (302, {'location': 'https://other.example.test/'}, b''),
    (200, {'content-encoding': 'gzip'}, b''),
    (200, {}, b'x' * (MAX_JWKS_BYTES + 1)),
    (200, {}, b'{"keys":[],"keys":[]}'),
    (200, {}, b'{"keys":NaN}'),
    (503, {}, b''),
])
def test_wire_response_fails_closed(status, headers, body):
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(status, headers=headers, content=body)

    with (
        httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client,
        pytest.raises(ValueError),
    ):
        retrieve_signing_set(client, URL)
    assert requests == [URL]


def test_unrelated_key_types_are_not_used(signing_keys):
    key = public_record(signing_keys[0])
    result = validated_signing_set({'keys': [{'kty': 'EC', 'kid': 'other'}, key]})
    assert result == {'keys': [{k: v for k, v in key.items() if k != 'key_ops'}]}
    assert json.dumps(result).find('other') == -1
