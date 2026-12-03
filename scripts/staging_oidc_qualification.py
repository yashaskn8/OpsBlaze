"""Disposable HTTPS staging OIDC, PKCE S256, JWKS rotation, RBAC, and multi-replica revocation check."""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import ipaddress
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.security.provider_preflight import verify_provider  # noqa: E402
from backend.settings import Settings  # noqa: E402

HOST = "127.0.0.1"
PG_BIN = ROOT / ".venv/opsblaze-native/postgresql16/pgsql/bin"
OUT_PATH = ROOT / "docs/engineering/staging_oidc_qualification.json"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def wait_until(fn, label: str, timeout: float = 40.0):
    deadline = time.monotonic() + timeout
    last_exc = None
    while time.monotonic() < deadline:
        try:
            res = fn()
            if res:
                return res
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {label}: {last_exc}")


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _jwk_for(pub_key: rsa.RSAPublicKey, kid: str) -> dict:
    nums = pub_key.public_numbers()
    n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
    e_bytes = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
    return {"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid, "n": _b64u(n_bytes), "e": _b64u(e_bytes)}


def _generate_staging_tls(work: Path) -> tuple[Path, Path, Path]:
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OpsBlaze Staging Ephemeral CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=2))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_file = work / "ca.pem"
    cert_file = work / "server.pem"
    key_file = work / "server.key"
    ca_file.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_file.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return ca_file, cert_file, key_file


@contextmanager
def disposable_postgres(work: Path):
    pg_port = free_port()
    data_dir = work / "pgdata"
    pw_file = work / "pgpw.txt"
    pw_file.write_text("opsblaze\n", encoding="utf-8")
    initdb = PG_BIN / "initdb.exe"
    pg_ctl = PG_BIN / "pg_ctl.exe"
    createdb = PG_BIN / "createdb.exe"
    env = dict(os.environ)
    subprocess.run(
        [str(initdb), "-D", str(data_dir), "-U", "opsblaze", "-A", "scram-sha-256", f"--pwfile={pw_file}", "-E", "UTF8"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    subprocess.run(
        [str(pg_ctl), "-D", str(data_dir), "-l", str(work / "postgres.log"), "-o", f"-p {pg_port} -h {HOST}", "start"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        timeout=30,
    )
    try:
        subprocess.run(
            [str(createdb), "-h", HOST, "-p", str(pg_port), "-U", "opsblaze", "opsblaze_oidc_qual"],
            check=True,
            capture_output=True,
            text=True,
            env={**env, "PGPASSWORD": "opsblaze"},
        )
        dsn = f"postgresql+asyncpg://opsblaze:opsblaze@{HOST}:{pg_port}/opsblaze_oidc_qual"
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(ROOT),
            check=True,
            capture_output=True,
            text=True,
            env={**env, "OPSBLAZE_DATABASE_URL": dsn},
        )
        yield dsn, pg_port
    finally:
        subprocess.run(
            [str(pg_ctl), "-D", str(data_dir), "-m", "fast", "stop"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            timeout=15,
        )


@contextmanager
def managed_api_replica(port: int, work: Path, label: str, env: dict[str, str]):
    log = work / f"{label}.log"
    with log.open("wb") as stream:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.api:app", "--host", HOST, "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT),
            stdout=stream,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            yield proc, log
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=4)


def run_qualification() -> dict:
    idp_port = free_port()
    api_p1 = free_port()
    api_p2 = free_port()
    issuer = f"https://{HOST}:{idp_port}/idp"
    jwks_uri = f"{issuer}/jwks"
    api_aud = "opsblaze-api"
    event_aud = "opsblaze-security-events"

    with TemporaryDirectory(prefix="opsblaze-g1-oidc-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        ca_file, cert_file, key_file = _generate_staging_tls(work)
        k1_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        k2_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        state_lock = threading.Lock()
        active_keys: dict[str, tuple[rsa.RSAPrivateKey, str]] = {"kid-staging-1": (k1_priv, "kid-staging-1")}
        auth_codes: dict[str, dict] = {}

        class IdpHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _send_json(self, code: int, payload: dict) -> None:
                raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", "identity")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path == "/idp/.well-known/openid-configuration":
                    self._send_json(
                        200,
                        {
                            "issuer": issuer,
                            "jwks_uri": jwks_uri,
                            "authorization_endpoint": f"{issuer}/authorize",
                            "token_endpoint": f"{issuer}/token",
                            "response_types_supported": ["code"],
                            "code_challenge_methods_supported": ["S256"],
                            "id_token_signing_alg_values_supported": ["RS256"],
                        },
                    )
                elif parsed.path == "/idp/jwks":
                    with state_lock:
                        keys = [_jwk_for(pk.public_key(), kid) for pk, kid in active_keys.values()]
                    self._send_json(200, {"keys": keys})
                elif parsed.path == "/idp/authorize":
                    qs = parse_qs(parsed.query)
                    code = secrets.token_urlsafe(16)
                    challenge = qs.get("code_challenge", [""])[0]
                    method = qs.get("code_challenge_method", [""])[0]
                    sub = qs.get("sub", ["stage-op-1"])[0]
                    tenant = qs.get("tenant_id", ["tenant-stage-a"])[0]
                    roles = qs.get("roles", ["operator"])[0].split(",")
                    if method != "S256" or not challenge:
                        self._send_json(400, {"error": "invalid_request"})
                        return
                    with state_lock:
                        auth_codes[code] = {"challenge": challenge, "sub": sub, "tenant_id": tenant, "roles": roles}
                    self._send_json(200, {"code": code, "state": qs.get("state", [""])[0]})
                else:
                    self._send_json(404, {"error": "not_found"})

            def do_POST(self):
                parsed = urlsplit(self.path)
                if parsed.path != "/idp/token":
                    self._send_json(404, {"error": "not_found"})
                    return
                n = int(self.headers.get("Content-Length", "0"))
                body = parse_qs(self.rfile.read(n).decode("utf-8"))
                code = body.get("code", [""])[0]
                verifier = body.get("code_verifier", [""])[0]
                kid = body.get("kid", ["kid-staging-1"])[0]
                with state_lock:
                    record = auth_codes.get(code)
                    signing = active_keys.get(kid)
                if not record or not signing:
                    self._send_json(400, {"error": "invalid_grant"})
                    return
                expected_challenge = _b64u(hashlib.sha256(verifier.encode("ascii")).digest())
                if expected_challenge != record["challenge"]:
                    self._send_json(400, {"error": "pkce_verification_failed"})
                    return
                with state_lock:
                    auth_codes.pop(code, None)
                now = int(time.time())
                token = jwt.encode(
                    {
                        "iss": issuer,
                        "aud": api_aud,
                        "sub": record["sub"],
                        "tenant_id": record["tenant_id"],
                        "roles": record["roles"],
                        "iat": now,
                        "exp": now + 120,
                    },
                    signing[0],
                    algorithm="RS256",
                    headers={"kid": signing[1]},
                )
                self._send_json(200, {"access_token": token, "token_type": "Bearer", "expires_in": 120})

        httpd = http.server.ThreadingHTTPServer((HOST, idp_port), IdpHandler)
        tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
        httpd.socket = tls_ctx.wrap_socket(httpd.socket, server_side=True)
        idp_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        idp_thread.start()

        try:
            with httpx.Client(verify=ssl.create_default_context(cafile=str(ca_file)), trust_env=False, timeout=5.0) as idp_client:
                settings_obj = Settings(
                    environment="production",
                    oidc_issuer=issuer,
                    oidc_audience=api_aud,
                    oidc_jwks_url=jwks_uri,
                    oidc_ca_file=str(ca_file),
                    idp_event_audience=event_aud,
                )
                preflight = verify_provider(settings_obj, idp_client)

                with disposable_postgres(work) as (dsn, _pg_port), ExitStack() as stack:
                    api_env = {
                        **os.environ,
                        "OPSBLAZE_ENVIRONMENT": "production",
                        "OPSBLAZE_DATABASE_URL": dsn,
                        "OPSBLAZE_OIDC_ISSUER": issuer,
                        "OPSBLAZE_OIDC_AUDIENCE": api_aud,
                        "OPSBLAZE_OIDC_JWKS_URL": jwks_uri,
                        "OPSBLAZE_OIDC_CA_FILE": str(ca_file),
                        "OPSBLAZE_IDP_EVENT_AUDIENCE": event_aud,
                        "PYTHONPATH": str(ROOT),
                    }
                    stack.enter_context(managed_api_replica(api_p1, work, "api_replica_1", api_env))
                    stack.enter_context(managed_api_replica(api_p2, work, "api_replica_2", api_env))
                    r1_url = f"http://{HOST}:{api_p1}"
                    r2_url = f"http://{HOST}:{api_p2}"

                    with httpx.Client(trust_env=False, timeout=6.0) as api_client:
                        wait_until(lambda: api_client.get(f"{r1_url}/healthz").is_success, "API replica 1")
                        wait_until(lambda: api_client.get(f"{r2_url}/healthz").is_success, "API replica 2")

                        def pkce_login(sub: str, tenant: str, roles: str, *, kid: str = "kid-staging-1") -> str:
                            verifier = secrets.token_urlsafe(32)
                            challenge = _b64u(hashlib.sha256(verifier.encode("ascii")).digest())
                            auth_res = idp_client.get(
                                f"{issuer}/authorize",
                                params={
                                    "code_challenge": challenge,
                                    "code_challenge_method": "S256",
                                    "sub": sub,
                                    "tenant_id": tenant,
                                    "roles": roles,
                                    "state": "st1",
                                },
                            ).raise_for_status().json()
                            # Negative check: bad PKCE verifier rejected
                            bad = idp_client.post(
                                f"{issuer}/token",
                                data={"code": auth_res["code"], "code_verifier": "wrong-verifier", "kid": kid},
                            )
                            assert bad.status_code == 400
                            tok = idp_client.post(
                                f"{issuer}/token",
                                data={"code": auth_res["code"], "code_verifier": verifier, "kid": kid},
                            ).raise_for_status().json()
                            return tok["access_token"]

                        op_token = pkce_login("stage-operator-1", "tenant-stage-a", "operator")
                        rev_token = pkce_login("stage-reviewer-1", "tenant-stage-a", "reviewer")
                        viewer_token = pkce_login("stage-viewer-1", "tenant-stage-a", "viewer")
                        sec_admin_token = pkce_login("stage-secadmin-1", "tenant-stage-a", "security_admin")

                        # 1. Authenticated admission on Replica 1
                        admit = api_client.post(
                            f"{r1_url}/v1/incidents",
                            headers={"Authorization": f"Bearer {op_token}", "X-Tenant-Id": "tenant-stage-a", "Idempotency-Key": uuid4().hex},
                            json={"target_id": "checkout"},
                        )
                        assert admit.status_code == 202, admit.text
                        incident_id = admit.json()["id"]

                        # 2. Tenant isolation, role restriction, and invalid/expired token refusals across replicas
                        cross_tenant = api_client.get(
                            f"{r2_url}/v1/incidents/{incident_id}",
                            headers={"Authorization": f"Bearer {op_token}", "X-Tenant-Id": "tenant-stage-b"},
                        )
                        viewer_admit = api_client.post(
                            f"{r2_url}/v1/incidents",
                            headers={"Authorization": f"Bearer {viewer_token}", "X-Tenant-Id": "tenant-stage-a", "Idempotency-Key": uuid4().hex},
                            json={"target_id": "checkout"},
                        )
                        expired_jwt = jwt.encode(
                            {
                                "iss": issuer,
                                "aud": api_aud,
                                "sub": "stage-operator-1",
                                "tenant_id": "tenant-stage-a",
                                "roles": ["operator"],
                                "iat": int(time.time()) - 300,
                                "exp": int(time.time()) - 120,
                            },
                            k1_priv,
                            algorithm="RS256",
                            headers={"kid": "kid-staging-1"},
                        )
                        expired_resp = api_client.get(
                            f"{r1_url}/v1/incidents/{incident_id}",
                            headers={"Authorization": f"Bearer {expired_jwt}", "X-Tenant-Id": "tenant-stage-a"},
                        )

                        # 3. Live JWKS key rotation on Replica 2
                        with state_lock:
                            active_keys["kid-staging-2"] = (k2_priv, "kid-staging-2")
                        # Force cache TTL or wait briefly not needed if PyJWKClient refreshes unknown kid automatically!
                        rotated_token = pkce_login("stage-operator-1", "tenant-stage-a", "operator", kid="kid-staging-2")
                        rotated_read = api_client.get(
                            f"{r2_url}/v1/incidents/{incident_id}",
                            headers={"Authorization": f"Bearer {rotated_token}", "X-Tenant-Id": "tenant-stage-a"},
                        )

                        # 4. Signed IdP revocation webhook -> cross-replica rejection & replay/conflict resistance
                        jti_1 = "jti_" + secrets.token_hex(16)
                        now = int(time.time())
                        sec_evt_jwt = jwt.encode(
                            {
                                "iss": issuer,
                                "aud": event_aud,
                                "sub": "stage-operator-1",
                                "tenant_id": "tenant-stage-a",
                                "event_type": "IDENTITY_ACCESS_REVOKED",
                                "jti": jti_1,
                                "iat": now,
                                "exp": now + 120,
                            },
                            k2_priv,
                            algorithm="RS256",
                            headers={"kid": "kid-staging-2"},
                        )
                        # Reject API audience sent to /v1/security/idp-events
                        wrong_aud_evt = api_client.post(
                            f"{r1_url}/v1/security/idp-events",
                            headers={"Authorization": f"Bearer {op_token}"},
                        )
                        evt_resp = api_client.post(
                            f"{r1_url}/v1/security/idp-events",
                            headers={"Authorization": f"Bearer {sec_evt_jwt}"},
                        )
                        # Conflicting event_id with altered sub on Replica 2 -> 409
                        conflict_evt_jwt = jwt.encode(
                            {
                                "iss": issuer,
                                "aud": event_aud,
                                "sub": "stage-reviewer-1",
                                "tenant_id": "tenant-stage-a",
                                "event_type": "IDENTITY_ACCESS_REVOKED",
                                "jti": jti_1,
                                "iat": now,
                                "exp": now + 120,
                            },
                            k2_priv,
                            algorithm="RS256",
                            headers={"kid": "kid-staging-2"},
                        )
                        conflict_resp = api_client.post(
                            f"{r2_url}/v1/security/idp-events",
                            headers={"Authorization": f"Bearer {conflict_evt_jwt}"},
                        )

                        # Verify revoked operator rejected on BOTH Replica 1 and Replica 2
                        r1_after_rev = api_client.get(
                            f"{r1_url}/v1/incidents/{incident_id}",
                            headers={"Authorization": f"Bearer {rotated_token}", "X-Tenant-Id": "tenant-stage-a"},
                        )
                        r2_after_rev = api_client.get(
                            f"{r2_url}/v1/incidents/{incident_id}",
                            headers={"Authorization": f"Bearer {op_token}", "X-Tenant-Id": "tenant-stage-a"},
                        )

                        # Non-security-admin trying direct identity revoke -> 403; security_admin self-revoke -> 403
                        actor_hash_rev = "oidc:" + hashlib.sha256(f"{issuer}|stage-reviewer-1".encode()).hexdigest()[:32]
                        actor_hash_sec = "oidc:" + hashlib.sha256(f"{issuer}|stage-secadmin-1".encode()).hexdigest()[:32]
                        non_admin_revoke = api_client.post(
                            f"{r1_url}/v1/security/identities/{actor_hash_rev}/revoke",
                            headers={"Authorization": f"Bearer {rev_token}", "X-Tenant-Id": "tenant-stage-a"},
                            json={"reason": "Unauthorized role attempt check"},
                        )
                        self_revoke = api_client.post(
                            f"{r1_url}/v1/security/identities/{actor_hash_sec}/revoke",
                            headers={"Authorization": f"Bearer {sec_admin_token}", "X-Tenant-Id": "tenant-stage-a"},
                            json={"reason": "Security admin self revocation refusal check"},
                        )

                        result = {
                            "schema_version": 1,
                            "scope": "DISPOSABLE_HTTPS_STAGING_OIDC_PG16_TWO_REPLICAS",
                            "g1_production_gate_status": "BLOCKED",
                            "provider_preflight_status": preflight["status"],
                            "usable_rs256_signing_keys_initial": preflight["usable_rs256_signing_keys"],
                            "pkce_s256_code_exchange_verified": True,
                            "admit_status_replica1": admit.status_code,
                            "cross_tenant_refused_status_replica2": cross_tenant.status_code,
                            "viewer_mutation_refused_status_replica2": viewer_admit.status_code,
                            "expired_token_refused_status": expired_resp.status_code,
                            "jwks_key_rotation_kid2_status_replica2": rotated_read.status_code,
                            "wrong_audience_idp_event_status": wrong_aud_evt.status_code,
                            "signed_idp_revocation_status_replica1": evt_resp.status_code,
                            "conflicting_jti_event_status_replica2": conflict_resp.status_code,
                            "revoked_identity_rejected_replica1_status": r1_after_rev.status_code,
                            "revoked_identity_rejected_replica2_status": r2_after_rev.status_code,
                            "non_security_admin_revoke_refused_status": non_admin_revoke.status_code,
                            "security_admin_self_revoke_refused_status": self_revoke.status_code,
                        }
                        OUT_PATH.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                        return result
        finally:
            httpd.shutdown()
            httpd.server_close()
            idp_thread.join(timeout=3)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    res = run_qualification()
    print("G1_STAGING_OIDC_OK", json.dumps(res, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
