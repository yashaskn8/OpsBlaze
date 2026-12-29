# Collective evidence audit

## What reached the decision

The [previous audit](../titan_genesis_iii/collective_results.json) found a common all-clear representation for nine injected and nine normal windows. Any deterministic rule on that representation must give all 18 the same answer. Changing a vote weight cannot restore information lost in the projection.

The active path starts with normalized, pseudonymous [events](../../../backend/security_ingest.py) and optional domain-specific observations. [The control plane](../../../backend/agentic_defense.py) enforces scope, time, budgets and permissions. It schedules analytical roles and passes findings to downstream reviewers. A role returns its own report plus [AgentOutput](../../../backend/agentic_contracts.py). The latter has references, observations, hypotheses, counterevidence, a bounded confidence, limitations, missing information, execution status and a literal false authorization flag. A role can retain numeric findings. The contract does not require a per-measurement series with units, baseline, uncertainty and time.

[Alert triage](../../../backend/security_infra_data.py) groups events by asset, source, action and outcome. It keeps identifiers but its direct operational branch looks for failure outcomes on metrics and logs. A deteriorating successful request can change latency without changing that branch. The graph ingests findings, hypotheses and references. Its independent evidence count deduplicates underlying observations. This protects provenance but cannot reconstruct missing numeric trajectories. [Review](../../../backend/collaborative_intelligence.py) uses asset outcomes, execution statuses and freshness. No independent freshness report was available for the capture adapter. Unknown and empty outcomes stayed unobserved. The [durable store](../../../backend/agentic_defense_store.py) persists the result payload and audit head and sets effect authorization and promotion eligibility false. It does not recover the discarded signal.

## Role inventory

Time and uncertainty below refer to the analytical inputs or summaries. Shared inputs create dependence even when roles are executed separately. The general confidence field is heuristic. Missing domain feeds cannot establish an absence of incidents. The capture study provided proxy metrics and error logs to native roles, with no transaction, identity, configuration, advisory or recovery feed.

| Role | Available observation and distinct contribution | Retained evidence, loss and shared dependence |
|---|---|---|
| Threat intelligence | Components, advisory and repository context as of cutoff | Cited threat matches and gaps. Shares inventory with exposure. No request trajectory. |
| Telemetry integrity | Source receipts, untrusted content and freshness | Admission quality and limitations. Missing coverage affects all consumers. A governance check. |
| Alert triage | Raw event signatures plus domain findings | Preserves conflicts and citations, reduces magnitude and chronology to priority and categories. Reuses domain findings. |
| Network intelligence | Five-minute network observations, peers, volume and flow state | Aggregate evidence by peer or asset. Shares flow observations with correlation. Individual traffic shape may be absent. |
| Identity intelligence | Principal and identity events | Groups authentication behavior. Shared event history with triage. Missing identity coverage is unresolved. |
| Endpoint intelligence | Endpoint observations and severity | Findings and citations. Shares device evidence with correlation. No full device signal history. |
| Exposure management | Inventory and component context | Prioritizes susceptible assets. Shares advisory evidence. Exposure alone cannot establish an active fault. |
| RCA investigation | Five-minute event window and evidence graph | Hypotheses and alternatives on cited observations. Inherits lost timing, missing modalities and uncertain direction. |
| Incident correlation | Cross-domain graph findings and five-minute observations | Temporal associations and links. Repeated references are dependent. Joint occurrence cannot identify propagation direction. |
| Predictive intelligence | Up to 48 preceding closed five-minute buckets per asset and source | Observable escalation summaries. Bucket aggregation loses within-bucket onset. Short series constrain forecasts. Reuses the event feed. |
| Response recommendation | Prioritized findings and policy | Recommendations inherit upstream errors. No new measurement or execution authority. |
| Independent verification | Evidence, limits, recommendations and policy | Verifies consistency and safety. Shared inputs may contain the same error. No independent incident labels. |
| Application/API security | Admitted API observations and response context | Request findings and citations. Shares request paths with operational roles. Cannot recover unreported transactions. |
| Cloud security | Configuration and cloud observations at cutoff | Configuration findings. Shares inventory context. Missing snapshots cannot imply compliance. |
| Data protection | Data-access observations and identities | Access patterns and cited findings. Depends on access logging and identity evidence. |
| Financial transaction intelligence | Transaction observations and time windows | Grouped transaction risk and missing coverage. Shared business activity can drive multiple aggregates. |
| Adversarial verification | Hypotheses, evidence and contradictions | Challenges unsupported reasoning. Reuses upstream observations. A review function. |
| Business impact intelligence | Findings, criticality and affected assets | Impact prioritization inherits scope and inventory uncertainty. No independent failure measurement. |
| Recovery outcome verification | Recovery observations and proposed response | Checks outcomes and evidence limitations. Missing post-action evidence remains unresolved. |

The controlled executor is outside the 19 analytical roles. No verifier was graded as a detector. Native scores use only the operational triage output and graph outcome. They are interface diagnostics because these paths lack an equivalent continuous training feed. The matched comparison is entirely within the new representation.

## Reconstruction and negative controls

[The offline card](../../../scripts/genesis4_collective.py) carries reference, source, family, upstream dependency, event and availability times, value or explicit missingness, baseline, scale, units, quality and measurement uncertainty. It rejects conflicting reuse of a reference and ignores information unavailable at issue time. Explanations keep original signed residuals, gaps and competing interpretations. Timestamps allow reconstruction of observed stretches. No unobserved onset is inferred.

Displacement, time-weighted persistence and endpoint change are separate transforms of the same streams. Signed asinh compression limits tail influence. Each upstream lineage contributes one envelope. Pair strength requires two lineages. Five grouped folds keep each development capture together. The meta-model uses only out-of-fold logits, masks and pair features for fitting. Dropping a family refits from its remaining observations. Removing a role refits the meta-model. The matched single calculation algebraically expands the masked affine predictors. Its maximum observed difference from the collective was 2.22 × 10⁻¹⁶. A separate pooled logistic control learns directly on the available features.

[Super Learner](https://pubmed.ncbi.nlm.nih.gov/17910531/?dopt=Abstract) motivated group-separated stacking. [Conformal Risk Control](https://arxiv.org/abs/2208.02814) motivates explicit risk accounting. Repeated workloads and the small chronological calibration sample do not justify an exchangeability guarantee. The calibration cutoff maximized F1 subject to at most one false referral on 12 negative windows. Separate logistic calibration produced the reported descriptive Brier scores. Raw sigmoid outputs remain ranking scores.

## Held results

See [all controls and ablations](collective.json), [paired uncertainty](paired.json) and [cross-system transfer](transfer.json). Each window allows one referral. AP assigns missing scores the bottom rank and is undefined when all are missing. A missing decision cannot earn a hit. Selective error counts mistakes among answered windows.

| Method on 20 injected and 20 preceding windows | Hits | False referrals | AP |
|---|---:|---:|---:|
| Collective | 19 | 0 | .998 |
| Matched single | 19 | 0 | .998 |
| Pooled single | 19 | 0 | .990 |
| Average | 19 | 0 | .994 |
| Maximum family | 18 | 1 | .991 |
| Development-selected individual, journal | 18 | 0 | .998 |
| Persistence alone | 18 | 0 | 1.000 |
| Native Core-12 and Extended-19, each | 2 | 0 | .550 |
| Graph | 0 | 0 | undefined, all 40 unknown |

Collective precision was 1, recall .95, F1 .974, selective error .025 and abstention zero. The separately calibrated Brier score was .072. Removing persistence reduced hits to 13. Removing journal volume reduced hits to 11 and added three false referrals. Dropping displacement or change retained 19 hits. Only displacement caught a unique event among those three roles, with two false referrals. Pairwise binary error correlations were .370 for displacement and persistence, −.039 for displacement and change, and .281 for persistence and change. Shared workload phase is a credible explanation for the very high journal performance.

The complete experimental scoring call including ablations took 2.03 ms median. Both native runs together took 5.79 ms median. These timings include different work and cannot prove a collective speed advantage.

On the separate 21-case OPS-Lite panel, frozen collective referral precision fell to 16/35, with 19 false referrals. Maximum-family AP was .929 versus .724 for the stack. Different trace semantics, missing fields and phase shifts expose poor transportability. **Reject a collective advantage and keep runtime policy unchanged.**
