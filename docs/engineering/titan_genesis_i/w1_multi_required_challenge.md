# Separate simultaneous-required-root challenge — same frozen source

W2 discovered that none of the original eighteen blind primary held cases required two *distinct* root services. The independent custodian selected all ten remaining eligible distinct-required-root cases after excluding the initial 30 case folders and the first 32 potentially exposed dataset-viewer rows: six Hotel and four TrainTicket, 20 required roots total. This is a purposely stratified challenge, not a random sample or estimate of multi-root prevalence. Its results are reported separately from the original 18. Models were not given individual target cardinalities or ground-truth propagation graphs. No retune, score-dependent model selection or modification to source 385f7f1.

- Frozen full predictions SHA-256: f418413ada77ff948c7775fd3bf4a3edf8950514f69c4986939e035dee63d943
- Initial five input SHA-256: 49299d822c8d68eed643a4b67645317348095954e3a33e09cb03409d9e9f17aa; prediction SHA-256 69aaeb152ff347e40e3ecea94dafe94b379b47b837fe33c4803d01af9c76c434
- Remaining five input SHA-256: d01866fa72c11b279ab2c83a18515124108484a21d1838425de727b23bd3de11; prediction SHA-256 ce6af9ff3ab2fc09313549f17afe6ae66c2870f2a42673410f4d74f05ca3aa27
- Same prepare/runner SHA-256 bindings as primary execution receipt. Ten unique admitted case IDs, ten complete outputs, no omissions or duplicate rows; all methods on full population.

## Independent W2 adjudication

Candidate discovery recalls 100% of required roots; a high ranking hit rate is **not** evidence of recovering all of them. All arms except earliest have required-or-accepted-equivalent any-root Top-1/3/5 counts 8/8/8 out of 10; earliest 6/8/8. Existing v4 MRR .820 and 8/8 correct among answered, competing MRR .814 and 7/8 correct among answered (8/10 answered).

| Competing variable-cardinality answer | Measured result |
|---|---:|
| Complete exact required-root set | **0/10** |
| All required roots recalled in selected set | **0/10** |
| Root set TP / FP / FN | 7 / 7 / 13 |
| Root precision / recall / F1 | .500 / .350 / .412 |
| Directed propagation edge TP / FP / FN | 3 / 2 / 47 |
| Directed propagation edge F1 | .109 |
| Propagation node TP / FP / FN | 13 / 5 / 34 |
| Propagation node F1 | .400 |

This is a consequential failure of completeness despite the attractive 80% any-root Top-1. It cannot support success of competing multi-root reasoning, causal-path reconstruction, or qualified production deployment. Fault types were not predicted.

## Scope, missingness and resources

There were 7,731 distinct per-case source gauge channels; 6,185 qualified minimum sample support. One case had genuinely empty incident gauge archive (normal 44,973 rows, incident 0) with incident spans still present. W2 verified the source schema and time semantics: this was not the previous timestamp-unit bug. All methods retain the case and candidate roster; metric-only methods cannot treat the missing modality as a positive diagnosis, and forced ranks can still contain unsupported ties. No invented zeros, temporal compression into spurious complete grids for conditional inference, or excluded missing-modality case.

All 654,525 raw span rows were submitted, no phase-budget omissions. Conditional fitting applied on only three of ten cases (nineteen gauge channels). Combined CPU preparation 32.031s. Ranking CPU seconds: robust maximum .185, dependency PageRank .238, native gauge default .778, v4 1.343, v5 1.219, native gauge+observed spans .470, robust-change 11.996, earliest 11.997, conditional residual 9.381, competing 21.378. These are local CPU totals, not full serving throughput or peak RAM. The supplemental native span arm has extra observations relative to metric-only ranking; this information distinction is not hidden.

**Disposition:** reject a default change. The primary study's limited conditional effect is not reproduced as superior complete root localization on this distinct required-root challenge. Keep the stronger simple and native comparators. A later experiment needs more diverse, separated multi-fault observations and a method that can distinguish competing plausible roots from propagated effects without truth-sized root-count priors. B05 remains partial research; comparable fresh enterprise Banking/Telecom qualification remains blocked. Promotion eligibility, real-world effect authority, production acceptance and independent external review remain false.
