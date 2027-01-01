# Genesis XVIII results and qualification

Baseline `5888555fa391dfef2f633d3b2a5f58902e594376`. The [design](design.json) and [coordinator protocol](protocol.json) separate historical regression, new simulations and external replays. Three specialists contributed to enterprise, structural inference and forecasting before the user stopped delegation. The coordinator retained their work, verified results and conducted the hidden-cause investigation alone. All evaluations shared a Windows workspace. Procedural separation provides no external certification. Every opened panel is now exposed.

## Decisions

* **Hidden causes.** The [red-team analysis](redteam.md) traced 55 of 56 historical graph errors to false links between children of a shared input. Withholding disputed links improved exact recovery from 8 to 38 of 64, but on mixed direct and shared paths it fell from 27 to 11 of 80. A correct graph still triggered false objections. Reject automatic deletion.
* **Structural inference.** The [solver report](scm.md) compares the same histories and windows across versions. The experimental fit improved shifted-site recovery from 420 to 430 of 576 versus XVII and used 19.89 vs 35.30 CPU seconds. The strongest older version scored 423. Uncertainty includes no gain. Exact site recovery and a supported causal conclusion are separate endpoints. Only 69/576 yielded a supported correct conclusion, with 507 abstentions. None of 144 truncated searches retained a selection. The implementation corrects even-sample medians, checks competing-graph completeness and prevents unsupported selection. Experimental scoring requires explicit opt-in. Collective shift recovery stayed at 190/196 and multi-lag target inclusion at 240/240.
* **Delay estimates.** On distinct generators, [conditioning on a measured fork](lag.json) scored 411/480 exact vs 257 for XVII and 416 for full vector autoregression. [Sparse target fitting](sparse_delay.json) scored 313/480 vs 41 and 203 but only 1/80 on serial dependence. [Comparing persistence models](innovation.json) scored 309/384 vs 126 for full vector autoregression but lost 58 to 63 of 64 on endogenous memory. Do not combine denominators or promote a universal winner.
* **Enterprise.** [Operational contrasts](enterprise.md) improved the matched Telecom top-one score from 18 to 25 of 51, but Banking dropped from 60 to 26 of 136. RCAEval multimodal fusion tied the re-fitted 675/735. The published 683 was not reproduced. Keep the resource contrast offline.
* **External transfer.** On [DeathStar Hotel](https://huggingface.co/datasets/poeely/Deathstar_RCA/tree/b6eeb17ed24a2927472f44514d5400c37cfc52f0), the [physical counter replay](hotel.json) scored all 200 stress windows, 140 singles and 60 pairs, with a separate initial reference and 21 healthy checks. This endpoint localizes co-located victims. The joint score ranked a victim first 7/200, found one exact set and no exact pair, and returned an empty set on 7/21 healthy checks. Peer ranking hit 5/200 but led on reciprocal rank (0.239 vs 0.230) and all-victim top-five (46% vs 28%). An [exploratory rolling reference](hotel_rolling.json) raised peer top-one to 10/200. No transfer qualification.
* **Failure warnings.** [Calendar-corrected prospective replay](backblaze.md) froze May thresholds before August. The three-day damage score caught 20/190 failures as issued episodes and exceeded the false-alert budget. Reject promotion.

## Acquisition and calibration

[Bounded decision search](../../../scripts/genesis18_policy.py) evaluates conditional evidence choices with a finite observation model. Every attempted read consumes its budget. The [historical comparison](adaptive_historical.json) keeps 448 cases per row. The denominator below counts cases where any permitted subset can satisfy the original evidence target. That target excludes unobserved origins in 56 cases. Full-budget recovery of all actual faults was 392/448.

| Reads / cost | Feasible | XVII successes | Joint successes |
|---|---:|---:|---:|
| 4 / 8 | 322 | 260 | 263 |
| 4 / 10 | 383 | 289 | 286 |
| 5 / 10 | 383 | 318 | 320 |
| 5 / 14 | 447 | 356 | 356 |
| 6 / 28 | 448 | 448 | 448 |

On [256 new systems](adaptive_fresh.json) at 5 reads and cost 10, 150 were feasible. Success rose from 100 to 108, with a paired 95% interval of −1.94 to +12.41 percentage points among feasible cases. Even complete evidence solved 224/256. A [separate reuse simulation](batch.json) charged the first topology read and reused only a matching, current snapshot. At 4 reads and cost 10 it improved XVII from 95 to 123/256 and joint search from 98 to 124/256. At 5 reads and cost 14 pooled XVII reached 184 and pooled joint search 187. The main benefit came from available information. No runtime cache or cross-tenant reuse was added.

[Calibration](calibration.json) used 144 streams with 2,000 held-out outcomes per stream and a separate 20% reserve for conformal calibration. At 500 verified labels, local stratified reliability lost to XIV on Brier score (0.115236 vs 0.113811) and 15-bin calibration error (0.032743 vs 0.030847). Nominal 90% coverage reached 89.50% vs 89.51%. Retain the comparator. Background includes [selective acquisition](https://arxiv.org/abs/1010.3091) and [conformal inference](https://arxiv.org/abs/2107.07511).

## Verification and boundaries

Native Windows regression recorded 4,603 passes, 714 passing subtests, two platform skips and 82 separately selected PostgreSQL and Temporal integration passes. The final focused XVIII run passed 64 tests including later red-team checks. These runs overlap. Frontend build, 72 Node tests, dependency rules, packaged accessibility and runtime dependency audit passed. No frontend source changed. Python compilation, correctness lint, 64-migration chain, six import contracts, zero detected cycles, gate alignment and Bandit medium/high scan passed. IX replay retained 400/400 safe decisions, 240/240 identifiable diagnoses and 320/320 per synthetic enterprise domain. Recovery lab retained 16/16 with zero unauthorized or duplicate executions. No new full coverage percentage or Linux qualification is claimed.

The solver remains off by default. Diagnostics cannot trigger recovery or grant permissions. No external production effect, automated promotion, scheduled task or mandatory remote runtime dependency was added. [G1–G6](../../production-acceptance-gates.md) remain external obligations.

For reproduction use the linked experiment protocols and matching `scripts/genesis18_*.py` modules from the repository root. The hidden-cause protocols publish the synthetic seeds. Exact replay of the other historical and private-seed studies requires the retained local seed files, pinned revisions and the indicated caches. Raw operational data, serialized estimators and local logs stay out of Git.
