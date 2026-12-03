"""G1 standalone open-source OIDC IdP + real Chromium browser PKCE + PG16 multi-replica qualification."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import ssl
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.security.provider_preflight import verify_provider  # noqa: E402
from backend.settings import Settings  # noqa: E402
from scripts.staging_oidc_qualification import (  # noqa: E402
    HOST,
    _generate_staging_tls,
    disposable_postgres,
    free_port,
    wait_until,
)

OUT_PATH = ROOT / "docs/engineering/g1_standalone_idp_evidence.json"


def _cert_spki_pin_b64(cert_path: Path) -> str:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    spki_der = cert.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return base64.b64encode(hashlib.sha256(spki_der).digest()).decode("ascii")


def _ensure_oidc_provider_entry(work: Path) -> Path:
    idp_dir = work / "idp-deps"
    idp_dir.mkdir(parents=True, exist_ok=True)
    npm = "npm.cmd" if os.name == "nt" else "npm"
    subprocess.run(
        [npm, "install", "--prefix", str(idp_dir), "--no-save", "--no-audit", "--no-fund", "--silent", "oidc-provider@9.16.0"],
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )
    return idp_dir / "node_modules/oidc-provider/lib/index.js"


def _build_oidc_frontend(work: Path, *, authority: str, client_id: str, scope: str) -> Path:
    dist_dir = work / "oidc-frontend-dist"
    vite_bin = ROOT / "frontend/node_modules/.bin" / ("vite.cmd" if os.name == "nt" else "vite")
    env = {
        **os.environ,
        "VITE_OIDC_AUTHORITY": authority,
        "VITE_OIDC_CLIENT_ID": client_id,
        "VITE_OIDC_SCOPE": scope,
    }
    subprocess.run(
        [str(vite_bin), "build", "--outDir", str(dist_dir), "--emptyOutDir"],
        cwd=str(ROOT / "frontend"),
        check=True,
        capture_output=True,
        text=True,
        env=env,
        timeout=90,
    )
    return dist_dir


@contextmanager
def managed_oidc_workbench_replica(port: int, work: Path, label: str, env: dict[str, str], frontend_dir: Path):
    log = work / f"{label}.log"
    with log.open("wb") as stream:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "backend.community",
                "--frontend-dir",
                str(frontend_dir),
                "--port",
                str(port),
            ],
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


def run_g1_qualification() -> dict:
    idp_port = free_port()
    r1_port = free_port()
    r2_port = free_port()
    issuer = f"https://{HOST}:{idp_port}"
    jwks_uri = f"{issuer}/jwks"
    api_aud = "opsblaze-api"
    event_aud = "opsblaze-security-events"
    client_id = "opsblaze-spa"
    admin_secret = secrets.token_hex(24)

    with TemporaryDirectory(prefix="opsblaze-g1-browser-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        ca_file, cert_file, key_file = _generate_staging_tls(work)
        spki_pin = _cert_spki_pin_b64(cert_file)
        oidc_entry = _ensure_oidc_provider_entry(work)
        frontend_dist = _build_oidc_frontend(
            work, authority=issuer, client_id=client_id, scope="openid opsblaze",
        )

        r1_url = f"http://{HOST}:{r1_port}"
        r2_url = f"http://{HOST}:{r2_port}"
        users = {
            "stage-operator-1": {"password": secrets.token_hex(12), "tenant_id": "tenant-stage-a", "roles": ["operator"]},
            "stage-reviewer-1": {"password": secrets.token_hex(12), "tenant_id": "tenant-stage-a", "roles": ["reviewer"]},
            "stage-viewer-1": {"password": secrets.token_hex(12), "tenant_id": "tenant-stage-a", "roles": ["viewer"]},
        }
        idp_cfg = {
            "port": idp_port,
            "issuer": issuer,
            "api_audience": api_aud,
            "event_audience": event_aud,
            "client_id": client_id,
            "admin_secret": admin_secret,
            "tls_cert": str(cert_file),
            "tls_key": str(key_file),
            "allowed_origins": [r1_url, r2_url],
            "redirect_uris": [f"{r1_url}/auth/callback", f"{r2_url}/auth/callback"],
            "post_logout_redirect_uris": [f"{r1_url}/", f"{r2_url}/"],
            "users": users,
        }
        cfg_file = work / "idp-config.json"
        cfg_file.write_text(json.dumps(idp_cfg), encoding="utf-8")

        idp_log = work / "idp.log"
        with idp_log.open("wb") as idp_stream:
            idp_proc = subprocess.Popen(
                [
                    "node",
                    str(ROOT / "scripts/g1_oidc_provider_server.mjs"),
                    "--config",
                    str(cfg_file),
                    "--oidc-provider-entry",
                    str(oidc_entry),
                ],
                cwd=str(ROOT),
                stdout=idp_stream,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                ssl_ctx = ssl.create_default_context(cafile=str(ca_file))
                with httpx.Client(verify=ssl_ctx, trust_env=False, timeout=5.0) as idp_client:
                    wait_until(
                        lambda: idp_client.get(f"{issuer}/.well-known/openid-configuration").is_success,
                        "standalone oidc-provider",
                    )
                    preflight = verify_provider(
                        Settings(
                            environment="production",
                            oidc_issuer=issuer,
                            oidc_audience=api_aud,
                            oidc_jwks_url=jwks_uri,
                            oidc_ca_file=str(ca_file),
                            idp_event_audience=event_aud,
                        ),
                        idp_client,
                    )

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
                    stack.enter_context(managed_oidc_workbench_replica(r1_port, work, "r1", api_env, frontend_dist))
                    stack.enter_context(managed_oidc_workbench_replica(r2_port, work, "r2", api_env, frontend_dist))
                    with httpx.Client(trust_env=False, timeout=6.0) as api_client:
                        wait_until(lambda: api_client.get(f"{r1_url}/healthz").is_success, "API replica 1")
                        wait_until(lambda: api_client.get(f"{r2_url}/healthz").is_success, "API replica 2")

                    node_res = subprocess.run(
                        [
                            "node",
                            str(ROOT / "frontend/tests/oidc-browser-qualification.mjs"),
                            "--r1",
                            r1_url,
                            "--r2",
                            r2_url,
                            "--idp",
                            issuer,
                            "--spki",
                            spki_pin,
                            "--admin-secret",
                            admin_secret,
                            "--creds",
                            json.dumps({k: {"password": v["password"], "tenant_id": v["tenant_id"]} for k, v in users.items()}),
                        ],
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        env={**os.environ, "NODE_EXTRA_CA_CERTS": str(ca_file)},
                        timeout=120,
                    )
                    if node_res.returncode != 0:
                        raise RuntimeError(f"Browser OIDC check failed:\nSTDOUT:\n{node_res.stdout}\nSTDERR:\n{node_res.stderr}")
                    browser_summary = json.loads(node_res.stdout.strip().splitlines()[-1])
                    report = {
                        "schema_version": 1,
                        "scope": "STANDALONE_OPEN_SOURCE_OIDC_BROWSER_PKCE_PG16_TWO_REPLICAS",
                        "g1_production_gate_status": "BLOCKED",
                        "identity_provider_software": "node-oidc-provider@9.16.0 (standalone MIT open-source OpenID-certified HTTPS server; non-Docker)",
                        "external_provider_disclaimer": "Loopback standalone staging IdP with synthetic credentials; awaiting organization-managed enterprise IdP and independent G1 human sign-off.",
                        "provider_preflight_status": preflight["status"],
                        "usable_rs256_signing_keys_initial": preflight["usable_rs256_signing_keys"],
                        **browser_summary,
                    }
                    OUT_PATH.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                    return report
            finally:
                if idp_proc.poll() is None:
                    idp_proc.terminate()
                    try:
                        idp_proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        idp_proc.kill()
                        idp_proc.wait(timeout=4)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    res = run_g1_qualification()
    print("G1_BROWSER_OIDC_OK", json.dumps(res, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
