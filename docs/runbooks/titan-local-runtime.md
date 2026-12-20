# TITAN local-only Python candidate (Linux x86-64, Python 3.12)

This is a parallel native Python package path, not a new supported release
profile, a deployment recipe, or a production qualification. Keep the
Community build and its existing lock unchanged until migration is approved.

From a clean checkout of the TITAN draft:

```sh
python3.12 -m venv .titan-build
.titan-build/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-build.lock
.titan-build/bin/python -m build --no-isolation --wheel --outdir dist
python3.12 -m venv .titan-runtime
.titan-runtime/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-titan-linux.lock
.titan-runtime/bin/python -m pip install --no-deps dist/*.whl
.titan-runtime/bin/python -m pip check
export OPSBLAZE_INFERENCE_MODE=local_only
.titan-runtime/bin/python -I scripts/verify_titan_package.py requirements-titan-linux.lock
```

The lock includes local scikit-learn and observability but not the OpenAI SDK or
A2A extra. Do not install Community's `ai` extra into this environment. Regenerate
with the command in the lock and independently review any dependency change.

For the API candidate, use `uvicorn backend.titan_api:create_app --factory`
rather than the Community entry point. The factory refuses to start without
`OPSBLAZE_INFERENCE_MODE=local_only`. Apply the same mode to every worker and
CLI process; do not provide model credentials. In local-only mode, the
legacy HTTP/SDK request boundaries refuse execution and the advisory runner
falls back without consulting cached model advice. An explicit attempt to
enable legacy advisory causes a settings error instead of silently enabling it.
Approved operational APIs (for example PostgreSQL, Temporal and telemetry)
are not inference APIs and still follow their existing controls.

Verification starts the installed ASGI app in-process, checks two read-only
endpoints, exercises a tiny local classifier, and fails if these actions call
Python socket connect/dns/send APIs. This is a smoke test, not network policy,
statistical calibration evidence, a full service startup, or a production test.
Existing simulator-only recovery and promotion restrictions are unchanged.
A production installer/service configuration, independent network egress
policies and native integration qualification remain open.

## Opt-in native systemd launch configuration

For authorized staging, the existing native hardening files can be paired with
a role-specific drop-in rendered from the repository root:

```sh
python -m scripts.titan_systemd opsblaze-api.service
python -m scripts.titan_systemd opsblaze-worker.service
```

The renderer only prints. It checks the tracked base units first and refuses
unknown roles. An operator may review and install each output as a drop-in for
the named service after arranging the locked environment at the existing venv
path. Apply it to every Python role present on a host: API, dispatcher,
incident worker, restricted projector, state-age monitor and maintenance.
The Temporal binary and retention timer are not Python roles and stay unchanged.
Manually started CLIs still require the local-only mode.

The replacement commands set local-only mode at process launch and remove
model credentials inherited from systemd. The API uses the validating factory.
The drop-in does not change users, credentials files, listeners, resource limits,
or capabilities. Check the effective units independently for other drop-ins
and environment files before authorizing any host startup. Rendering and source
checks are not native PostgreSQL/Temporal, egress, or production evidence.

## Disposable CI integration

The TITAN workflow also migrates a new loopback PostgreSQL database and runs
the installed monitoring activities against a native Temporal development
server. The worker uses a dedicated source-bound PostgreSQL login, not the
database owner. Only the Prometheus observation and one lost-reply event are
fixtures. The workflow, retry, transactional writes, and authenticated read
route use the installed runtime. The scenario requires two observations and
two runs, no duplicate collection after a lost reply, explicit insufficient
telemetry when samples are absent, a denied cross-tenant read, and zero
effect receipts. Older values are not treated as a live health guarantee.

The runner refuses non-disposable database names, non-loopback DSNs,
unexpected roles, a production environment, and a database containing existing
monitoring or effect rows. It never deploys a service. Passing does not qualify
a real telemetry provider, systemd on a host, multi-host availability, upstream
traffic protection, independent network egress, or live recovery.

## Loopback-only systemd staging gate

`python -m scripts.titan_systemd opsblaze-api.service --loopback-only` adds
systemd's cgroup-level IPv4/IPv6 filtering to the opt-in drop-in. All
non-loopback IPv4/IPv6 addresses are denied, including private network peers;
this option is for staging with local dependencies, not a distributed host
allowlist. Ordinary mode rendering is unchanged. Parent slice policies
also apply. A loopback proxy or another service can still have its own
egress; the restriction is not host-wide or a substitute for infrastructure policy.

The [systemd resource control documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html#IPAddressAllow=ADDRESS[/PREFIXLENGTH%E2%80%A6])
notes that support depends on the kernel and cgroup environment. The hosted
runner gate requires successful unrestricted controls before and after the
restricted run for both address families, plus successful loopback connections
and failed non-loopback connections under the rendered rules. All four listeners
are bound to the same disposable VM; the test sends nothing to an outside host.
The gate also starts the installed API as its dedicated service user and
verifies effective local-only mode, no inherited inference key, HTTP
liveness and the unchanged simulator-only release profile. The harness
refuses an existing OpsBlaze host and runs only on a GitHub-hosted runner.

This is isolated systemd/TCP qualification. It is not production service
readiness, multi-host policy verification, or authorization for live recovery.

## Distributed private-peer staging

For a host with non-loopback dependencies, review an operator-owned file with
exact private addresses, one service role at a time:

```json
{
  "version": 1,
  "roles": {
    "opsblaze-api.service": {
      "postgresql": ["10.20.1.11"],
      "temporal": ["fd42:20::12"],
      "telemetry": ["10.20.1.13"]
    },
    "opsblaze-projector.service": {
      "postgresql": ["10.20.1.11"]
    }
  }
}
```

```sh
python -m scripts.titan_systemd opsblaze-api.service --distributed-policy /path/to/reviewed-peers.json
```

The sample addresses are illustrative, not approved destinations. The renderer
prints only; it does not install a service or contact any peer. With the
distributed option, the filter denies everything except loopback and the
selected role's explicitly listed RFC1918 IPv4 and locally assigned IPv6 ULA
hosts. It rejects names, networks/CIDRs, public addresses, duplicate entries,
unknown roles and invalid service categories. Every role entry is validated;
the selected role must be present. A service can have up to eight addresses.
Other roles' entries do not expand the selected role's filter. Existing
loopback-only and unfiltered local-only modes remain separate and unchanged.

systemd's IP policy applies in both directions and does not restrict ports or
authenticate peers. Keep the API loopback listener and authenticated proxy
boundary. Independently enforce destination ports in the network firewall,
verify effective parent slice and unit policies, and keep application TLS and
credentials in force. Plan controlled address resolution separately; ambient
DNS does not expand this list. Pinning a host IP does not pin its service
certificate or identity.

Hosted fixture tests use both loopback and assigned private IPv4/IPv6 peer
addresses on the disposable runner. The distributed filter must allow those
approved peers and still deny both unapproved fixture addresses. These are
TCP reachability tests, not cross-host PostgreSQL, Temporal, OTLP or IdP
qualification. Do not install the profile on a shared or production host
without separately approving and testing the actual service endpoints.

## PostgreSQL server identity in TITAN staging

The private-peer filter cannot authenticate PostgreSQL. For an approved
staging endpoint, additionally set both values in the applicable service
environment files and the migration job:

```text
OPSBLAZE_TITAN_POSTGRES_TLS=verify-full
OPSBLAZE_TITAN_POSTGRES_CA_FILE=/etc/opsblaze/trust/postgresql-ca.pem
```

Use a root-owned, operator-reviewed CA bundle readable by the actual service
user. Use one explicit `postgresql+asyncpg` TCP authority (login, host, port and
database, no DSN query parameters) per applicable URL. The host must match a
DNS or IP subject alternative name on the server certificate. DNS names
require separately approved resolution and kernel reachability. A cert
common name alone is not accepted, and the app will not fall back to the
system trust store or a plaintext connection. If either TLS variable is
configured, a missing or invalid counterpart is an error. Leave both unset
only for compatibility with the isolated fixture or existing Community
profile. Restart affected services after rotating the CA bundle so new
connections use the new configuration.

The policy covers the main runtime pool, monitoring ingest pool, experience
projector, Alembic online and the direct PostgreSQL notification listener.
A listener failure uses the existing database polling path, not a weaker
transport. This is server authentication only, not client-certificate auth.
Do not use API liveness as database readiness. Review PostgreSQL role grants,
destination ports and network policies separately. The disposable native
gate uses a real loopback PostgreSQL server. It checks encrypted API/ingest
and notification connections, incorrect identity and CA rejections, and
rejection when a working server has TLS disabled. Neither this option nor
the hosted test verifies real distributed endpoints, Temporal identity,
OTLP, IdP, or live effects.

### Temporal service identity

Set OPSBLAZE_TEMPORAL_TLS_ENABLED and OPSBLAZE_TEMPORAL_MTLS_REQUIRED to true
for a private mTLS deployment. Supply OPSBLAZE_TEMPORAL_ADDRESS (host and port),
OPSBLAZE_TEMPORAL_NAMESPACE, OPSBLAZE_TEMPORAL_SERVER_NAME (the DNS SAN),
OPSBLAZE_TEMPORAL_CA_FILE, OPSBLAZE_TEMPORAL_CLIENT_CERT_FILE and
OPSBLAZE_TEMPORAL_CLIENT_KEY_FILE. Use absolute regular PEM files and a
service-owned private key with mode 0600. Use a distinct principal for each
role. The server must enforce the client CA and namespace permissions.

For rotation, distribute overlapping CA trust first. Stage matching certificate
and key files, switch paths together and restart one drained worker at a time.
A running connection retains its identity. Check Temporal health and the server
audit identity before withdrawing old trust. Verify that expired, revoked and
cross-namespace identities are denied by the intended deployment. Retain its
logs and independent review for G1 and G3. The disposable SDK test exercises
a loopback mTLS terminator and native development server only.

Run the local transport check with
`python -m pytest -q -o addopts= tests/test_temporal_mtls.py`.
