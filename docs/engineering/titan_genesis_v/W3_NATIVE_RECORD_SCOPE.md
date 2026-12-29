# W3 third-wave: verified false contradictory evidence in the native graph

**A narrow native correctness fix on baseline 29269da93e2afc49074e79a26ff4a0750f902e6e.**
No new probability-weighting ensemble, incident classification threshold, causal
model, automated action or production acceptance. C1/C2/C3 negative research
receipts remain unchanged. No fresh operational accuracy number.

## Actual failure and correction

The data-protection role correctly distinguished an unauthorized structured
access from an unrelated approved backup. But the approved access was placed
in an asset-level generic counterevidence field. The graph linked it as a
contradiction against every finding on the asset. Native RCA echoed that
disagreement and adversarial verification turned it into a benign-alternative
challenge. A separate principal's approved access to another dataset does not
explain the unauthorized access. This is a provenance/scope error, not evidence
of a benign interpretation being independently measured.

We used the exact [DataAccessObservation](../../../backend/data_access_evidence.py)
predicate already used to publish such approved access context. The trusted
primary graph binder now carries the derived record-specific scope and checks
it in canonical identity/alias conflicts. The [analysis
role](../../../backend/security_infra_data.py) retains the original
counterevidence details and cites, with an explicit access-record-only scope.
[EvidenceGraph](../../../backend/collaborative_intelligence.py) limits
contradiction to an exact canonical access record only if all of the following
match: originating data-protection role, a single resolved data reference,
asset, scope and the typed primary-record context. A tag, similar asset,
same principal, a role name or arbitrary detail alone cannot narrow a
challenge. Exact aliases preserve a same-primary-record contest, and
unresolved, forged or conflicting scope stays conservatively generic. The
scope is part of immutable conflict checking. Ordinary category review does
not do extra citation resolution unless a valid limited scope requires it.
Current in-window contexts have a separate record count; they do not add
positive evidence or count as unrelated negative votes.

This is distinct *record* contribution, not statistical independence:
an access event may share a cause with endpoint telemetry. The schema does
not prove an upstream source identity for DLP receipts. The graph still
reports `unknown_upstream_source`, `independence_proven=false`, no
effect authority and no confirmed compromise. No recommendation or
independent verification predicate changed. Freshness and missing inputs
remain explicit; no healthy inference from approved-only context.
The design is consistent with the [W3C PROV data model](https://www.w3.org/TR/prov-dm/)
distinction between underlying entities and their derived statements; two
agents citing a single entity cannot constitute two independent observations.

## Exact native evidence

[Executable controlled witness](../../../scripts/genesis5_w3_scope_receipt.py)
on baseline and corrected trees with identical local inputs,
[BEFORE](W3_SCOPE_BEFORE.json),
[AFTER](W3_SCOPE_AFTER.json). Actual signed-policy ablations use supported
native control-plane policy and the real 19 or 12 analytical-role profiles;
no fake agent outputs for these native cases. Test setup owns the simulated
freshness declaration, not proof of external enrollment. Pseudonymous
test fixtures only.

| Native case | Baseline outcome / distinct suspicious records / review challenges | Corrected |
|---|---|---|
| Suspicious access only | suspicious / 1 / 0 | same |
| Approved access only | review_required / 0 / 1 | insufficient_evidence / 0 / 0 |
| Same asset independent approved + unauthorized access | review_required / 1 / 3 | suspicious / 1 / 0 |
| Full DLP + endpoint, approved context present | review_required / 3 / 3 | suspicious / 3 / 0 |
| Signed-policy DLP role omitted | suspicious / 2 / 0 | same |
| Signed-policy endpoint omitted | review_required / 1 / 3 | suspicious / 1 / 0 |
| Both omitted | no assets | no assets |
| Core12 profile | suspicious / 2 / 0 | same |
| Unknown freshness | unknown / 3 / 3 | unknown / 3 / 0 |
| Actual single endpoint challenge | review_required / 2 / 5 | review_required / 2 / 4 |
| Conflicting access receipt | no admitted asset | same |

Full finding counts are 2 from two distinct endpoint records and 1 from a
structured DLP record, not the number of agents. Triage repeats references,
never adds positive primary-record mass. Removing DLP loses one record,
removing endpoint loses two, removing both leaves none. The domain roles
contribute separately observable typed records; no assertion of independent
error mechanisms or additional classification accuracy on real systems.

Thirteen matched native scenarios (including shuffled arrival and unrelated
different-asset access) preserved exact recommendation-type lists,
verification verdicts, recovery-state fields (except run-dependent provenance
hash), executor authority flags, effect=false and promotion=false. All
Extended-19 recovery components report NO_ACTION_EXECUTED and no closure
eligibility; Core12 has no recovery-executor profile. A real single-endpoint
review challenge is retained; only its irrelevant DLP-context challenge is
removed. Wrong subject, absent reference, incorrect detail, generic role,
unverified scope and disagreeing primary aliases keep conservative challenge
behavior. New tests also cover stale evidence (outside current review),
cross-tenant rejection at graph and native boundaries, and conflicting
same-ID access serialization.

Final single compatible focused regression roster executed on the corrected
revision with W6-provided isolated pytest 9.2.0 and pytest-asyncio, Python
3.12, one BLAS thread: **238 passed, 7 subtests**, zero failures (12.42s).
One pre-existing asyncio fixture-scope deprecation warning. Only this roster
is claimed: no new global coverage, complete native platform qualification,
or held-field accuracy. The additive `record_scoped_contexts` count removes
no response keys; repository search found no exact-key schema consumer
of the asset record in frontend/backend. Independent W6 source review
confirmed trusted scope logic, requested stale/tenant/recovery tests, now
included. The initial 236-node pass was followed by the final additional
two test methods, not added to it.

## Identifiability and fresh source admission

A graph cannot decide that two sensors are independent just from distinct
record IDs, source labels or analyst outputs. A primary event may be repeated
by several systems, a shared workload may drive both types, and absent data
cannot establish absence of incident. Verifying narrower scope and unique
rooted evidence permits conservative distinct contributions. Stronger
scientific qualification needs independently admitted modality lineage and
timing, normal coverage, and held incident/root labels.

Metadata-only search this round:
- [Cloud-OpsBench](https://huggingface.co/datasets/LLM4Ops/Cloud-OpsBench)
  MIT, 754 recorded cases across two microservice systems, cached diagnostic
  responses and label-bearing metadata/golden trajectories. The publisher
  card unexpectedly rendered a label-bearing viewer; **the entire default
  preview batch and indexed example rows are exposed**. W6 notified, no
  further case fetch or view, no golden trajectory read, no diagnostic tool
  invocation. No verified independent normal captures or protected time
  receipt separation; not admitted. Any future proposal needs W6 to freeze a
  genuinely nonexposed roster without answer-bearing fields.
- [CloudIR-Bench](https://arxiv.org/abs/2610.29185): real report-derived
  incidents and engineering reasoning, not verified independent raw
  typed event opportunities; no case inspection. Could support a separately
  defined text-based RCA task, not the current evidence graph accuracy gate.
- [Cloud Uptime Archive](https://zenodo.org/records/14712442):
  operator/user outage intervals; no admitted record-level link to typed
  access and endpoint observations. The two report streams alone do not
  prove independence. No archive fetched.

No lawful adequate fresh operational cohort was acquired; no source was
scored and no old result reclassified. The fix addresses a directly
reproduced collaboration failure; it cannot establish superiority or
real-world accuracy without the requested independent cohort.
