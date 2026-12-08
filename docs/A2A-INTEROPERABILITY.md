# A2A interoperability extension

OpsBlaze supports the A2A 1.0 JSON-RPC binding for deterministic operational investigations and scoped evidence retrieval. This separately installed development extension is disabled by default. The V1 acceptance and recovery contract governs the base application.

Install the official pinned SDK with `python -m pip install '.[a2a]'` and apply the existing Alembic migration chain. Enable the adapter on the API and its incident workers after upgrading both components to the same revision.

| Environment variable | Value |
| --- | --- |
| `OPSBLAZE_A2A_ENABLED` | `true` for an authorized development deployment |
| `OPSBLAZE_A2A_URL` | Fixed advertised endpoint, such as `http://127.0.0.1:8000/a2a`. HTTPS is required away from loopback. |
| `OPSBLAZE_A2A_REVISION` | Full 40-character Git commit of the deployment |
| `OPSBLAZE_A2A_PEER_SHA256` | JSON object mapping each allowed tenant to the SHA-256 digest of its distinct random bearer token |

Use at least 32 random token characters and distribute tokens privately. Each bearer authorizes only its configured tenant. A token rotation revokes access to the tasks admitted by the old credential. Native operator and reviewer tokens do not grant A2A access. Keep the configured incident worker and outbox dispatcher online.

Discover the interface at `/.well-known/agent-card.json`. Send `A2A-Version: 1.0` and `Authorization: Bearer TOKEN` with JSON-RPC operations. Each `SendMessage` uses a standalone user message with one JSON data part. Reuse the same `messageId` only for the same intent. Poll submitted and working tasks using `GetTask`. `ListTasks` uses bounded, owner-scoped pagination. `CancelTask` records a native cancel request and the task becomes canceled when Temporal acknowledges it.

| Skill | JSON data part | Result |
| --- | --- | --- |
| `investigate-incident` | `{"skill":"investigate-incident","targetId":"checkout"}` | An approved operational target investigation with bounded probes, assessment, evidence references, and registration revision |
| `forensic-evidence` | `{"skill":"forensic-evidence","evidenceId":"<UUID>"}` | Scoped evidence provenance, source version, and digest. Expired or unavailable evidence fails closed. |
| `service-health` | `{"skill":"service-health","sourceId":"monitor"}` | Approved monitoring snapshot digest, freshness, and aggregate review status |

The extension supports one task per message. The Agent Card advertises the implemented JSON-RPC interface and its three skills. Streaming, webhooks, extended cards, outbound delegation, and production operation are outside the enabled capabilities. It issues no effect permits or approvals. Activity spans carry the configured source revision and the task's target configuration revision. [A2A 1.0 specification](https://a2a-protocol.org/v1.0.0/specification/)

## Read-only diagnosis of schema and process faults

The tenant-scoped target registry can include an optional `runtime_diagnostics` object. Set `service` to one of the target's health service names, `endpoint` to a trusted deployment observer's read-only JSON endpoint, and `database_engine` to `sqlite` or `postgres` if the observer checks required schema. The observer must remain reachable when the monitored process stops and have only read authority. The endpoint follows the operational registry's existing URL rules.

The response includes the matching `service`, a timezone-aware `observed_at`, and at least one measured boolean, `process_running` from the process supervisor or `schema_present` from required schema metadata. Use `null` for an unmeasured value. The probe retains those observations and the registry's database engine. A schema or stopped-process attribution requires agreeing readiness and runtime observations within ten seconds. The extra probe uses one slot in the existing incident budget. Missing or contradictory evidence cannot establish either cause, and the investigation remains read-only.

If the first runtime observation is stale or the observer has a transport failure, the investigator can spend one remaining slot on a fresh read from the same authorized source. Both attempts remain recorded. The first result does not support a diagnosis, and the fresh result must still agree with readiness within the ten-second window.
