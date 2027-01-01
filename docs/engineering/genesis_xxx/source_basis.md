# GENESIS XXX source-basis acquisition research (controlled only)

This is **new information**, not a replacement for historical passive causal coverage or previously frozen adaptive graph/support results. The restoration-only search is limited by observational indistinguishability: paths not excited by a local fault may produce identical admitted observations. A pre-approved known exogenous excitation can reveal an otherwise silent structural path. This is ordinary experimental design, not a novelty or deployment claim. Relevant prior art: [Hauser and Bühlmann, 2012](https://arxiv.org/abs/1205.4174); [Yang et al., 2018](https://proceedings.mlr.press/v80/yang18a.html).

The finite structural model has a DAG chosen from the supplied complete family, one externally calibrated bounded finite nonzero edge-gain grid, and persistent local support/magnitudes from a second finite grid. For each paired restoration, the signal at a scalar endpoint is the linear transfer of the restored subset. A source-bearing paired reading instead transfers all persistent local shifts plus one independently known signed source excitation of magnitude at most eight. Each matched block has one shared bounded integer nuisance, and each scalar reading a bounded error. The model does not assume a physical instrument performs this operation, establish either persistence or source magnitude, or recast graph identity as causal certification. An external source must establish fidelity and bounds. The source-bearing probe performs an **additional synthetic excitation**, which is recorded separately from scalar paired-read cost.

`evaluate_basis` enumerates all finite feasible graph/support/parameter points within explicit caps; the same nuisance must satisfy all observations in its block. It uses compatible outcome signatures to choose a two-step minimax contingent policy, without the hidden state or actual unacquired results. A capped search withholds recommendations. Exact graph, exact support, and exact joint pair are separate metrics, all model-conditional. The unchanged restoration-only menu and the combined menu share the initial observation and the cap of two additional paired scalar reads (each pair comprises two scalar samples). The combined menu includes additional source excitation actions, not cost-free information; total raw samples are twice additional reads. The same combined menu also has a strong one-step minimax replanning comparator.

## Disclosed development population, not independent unseen qualification

24 randomized three-graph unit-gain coarse/noisy trials + 24 precise trials. Both menus receive identical initial evidence. No truth exclusion, false exact conditional result, causal certification or work cap on model-conforming trials. All possible observation values generated before each recommendation. The precise and coarse arms share state-generating seed but not measurement representation.

| Metric | Coarse restoration only | Coarse combined | Coarse combined greedy | Precise restoration only | Precise combined | Precise combined greedy |
|---|---:|---:|---:|---:|---:|---:|
| Graph target: exact graph | 1/24 | 24/24 | 21/24 | 8/24 | 24/24 | 24/24 |
| Graph target: exact support | 0/24 | 2/24 | 0/24 | 9/24 | 9/24 | 9/24 |
| Graph target: extra scalar pairs | 47 | 44 | 39 | 43 | 36 | 35 |
| Graph target: extra synthetic excitations | 0 | 42 | 39 | 0 | 30 | 33 |
| Joint target: exact pair | 0/24 | 1/24 | 2/24 | 6/24 | 17/24 | 18/24 |
| Joint target: exact support | 0/24 | 1/24 | 2/24 | 14/24 | 20/24 | 19/24 |
| Joint target: extra scalar pairs | 48 | 48 | 48 | 46 | 44 | 46 |
| Joint target: extra synthetic excitations | 0 | 39 | 40 | 0 | 26 | 29 |

Observed precision in this narrow model is not evidence of physical fidelity, and optimization of worst-case label ambiguity does not guarantee a better realized rate than adaptive greedy. Joint exact recovery remains weak in coarse data; all adverse outcomes are preserved. Exact feasible-set projection tested against independent weighted path arithmetic on 72 signed/noisy cases, and exact minimax objective against brute complete policy enumeration on 24 small cases. Three scoped test methods passed.

## Negative control: absent excitation with false attestation

24 separately seeded synthetic sham trials deliberately omit the claimed excitation. When the unverified contract is *falsely* marked grounded, 15/24 give the wrong conditional singleton graph and exclude the true pair; no contradiction is detected on this attack. This is an out-of-contract failure and reason **not** to deploy the adapter as an operational diagnostic. Grounding set false withholds all 24/24. There are zero causal certifications in both arms. Signatures/receipts/checksums and booleans do not establish an actual excitation, physically valid magnitude, source localization, absence of cointerventions, or correct propagation family. Independently calibrated measurements and source-mechanism validation are necessary for operational use. No source acquisition or runtime behavior is implemented here.

## Reproduction

```
python -B -m unittest discover -s tests -p test_genesis32_source_basis.py -v
python -B -m scripts.genesis32_source_basis_lab
python -B -m scripts.genesis32_source_basis_sham
```

Raw disclosed aggregate counts in adjacent JSON files. Independently held labels are excluded from these artifacts. The model is not a claim against historical DeathStar, hidden graph, supported causal coverage, or field benchmarks; no such metric is rewritten.

## Independent fresh result: new source contrasts help, but conditional transfer is limited

28 candidate read banks were frozen before source access. Exact projection agreed with independent oracle and retained truth across all 28. The two-read planner completed 27/28 for each target; one work-cap exhaustion remains a failure, not an omitted success. Matched complete graph recovery restoration-only 1/27, combined menu greedy 4/27, combined minimax 5/27. Combined greedy paid 48 scalar readouts (33 source stimuli), minimax 52 (35 stimuli). Support recovery restoration-only 0/27, combined greedy 1/27 and minimax 2/27; both paid 54 scalar readouts (20 and 19 source stimuli). Joint graph/support exact recovery stayed 0/27; both paid 54 (25 and 26 stimuli). Full-menu actual ceilings on this independently held finite profile increased graph 1→9, support 1→11, joint 0→3 of 28. These new controlled source measurements explicitly cost additional excitation information and are not a passive historical recovery. Given weak independent transfer and the false-attestation sham, no operational promotion; the disclosed 24/24 results must not substitute for these held outcomes. Frozen source SHA-256 `fd3022cc1889d072399068f9c18529324731a96963c1c62c05b0996f13e81985`.
