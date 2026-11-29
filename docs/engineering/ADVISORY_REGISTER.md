# Simulator model calls and guardrails

## Model call register

| Protocol and entry point | Typed input and output | Authority and fallback |
|---|---|---|
| `advisory-readonly-v1`, `advisory_protocol.request_advice`, `responses.parse` | The fixed unhealthy health observation and a two-field Pydantic response (`ReadOnlyAdvice`). The server validates the probe/reason combination. | Legacy pinned routes only in the normal activity. Unusable responses resume the deterministic investigation. |
| `advisory-tools-v2`, `advisory_protocol.request_advice`, `responses.create` | The fixed unhealthy health observation and two strict empty-object functions. A completed response must select exactly one allowed function. | Request a version read through the scoped probe gateway, or abstain for human review. An invalid, late or over-budget answer cannot authorize an action. |

The sole SDK constructor is `backend.investigator.advisory.advise_after_unhealthy`. Both protocol revisions use the operator-configured provider credential and model identifier, a fixed instruction, the fixed health fact, protocol schema, output cap and storage setting. The SDK supplies authentication, SDK metadata and network connection information to the configured endpoint. A provider can observe that the development simulator produced an unhealthy observation. No incident, tenant, target or evidence identifier, raw excerpt, user-entered text, earlier conversation or lesson is an input field. Provider usage is recorded separately from the outcome. The fixed input needs no text truncation.

## Guardrail register

| Protected invariant | Enforcement and authority | Required condition and safe refusal | Negative regression and residual limitation |
|---|---|---|---|
| Tenant and source integrity | Advisory reservation transaction, incident and evidence tables | The first successful scoped health probe matches the current target version and digest. Otherwise the call is skipped. | `test_unusable_context_cannot_spend_or_call`. A target can change after observation, so the plan gateway rechecks it. |
| Bounded disclosure | The two provider request builders accept a model ID and protocol revision | Only fixed input and the allowlisted schemas can leave the process. Corrupt evidence fails before spend. | `test_sdk_wire_contract`, `test_pinned_tool_advice_through_activity`. The provider receives transport metadata. |
| Tool scope | Typed decoder and the read-only probe gateway | Unrecognized names, extra arguments and ambiguous responses trigger fallback. The server chooses the target and checks capability expiry. | `test_sdk_wire_contract`, `test_forbidden_probe_denied_without_external_effect`. External adapter qualification remains G2. |
| Token and time budgets | Tenant budget window, per-incident reservation and investigation clock | Over-budget advice is discarded. Late probes cannot produce plans. No automatic provider retries. | `test_above_reservation_usage_is_recorded_and_blocks_further_spend`, `test_version_result_after_investigation_deadline_cannot_propose`. A lost provider reply leaves usage unknown. |
| Stable replay | Route pin, advisory row and Temporal history | Unsupported protocol revisions abstain. A competing retry chooses durable fallback. A late response may settle usage only. | `test_deployed_advisory_route_uses_recorded_contract`, `test_late_bill_settled_once_after_competing_activity_falls_back`. Native tests use synthetic provider responses. |
| Human authority over effects | Plan gateway, reviewer role, evidence digest and approval epoch | Changed, expired or rejected evidence or approval prevents dispatch. Read-only investigation cannot approve a plan. | `test_incident_creator_cannot_approve_own_plan`, `test_approved_plan_does_not_execute_after_evidence_is_tampered`. G1 and G2 require external evidence. |
| Consent and lower-trust memory | Projector role, lesson retrieval and current evidence assessment | Revocation invalidates eligible lessons. A lesson cannot replace fresh observations. | `test_consent_revocation_cascades_to_lessons`, `test_rehashed_but_false_observation_abstains_before_plan`. E4 effectiveness remains unverified. |
| Evaluation and promotion | Held-out oracle, shadow rollout policy and release gates | Overlapping training families invalidate a comparison. A synthetic evaluation grants no live rollout permission. | `test_training_family_in_holdout_is_rejected`, `test_synthetic_heldout_offline_pass_never_authorizes_policy`. Independent G4 and G6 evidence is outstanding. |
