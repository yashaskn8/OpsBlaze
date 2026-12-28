# W1 cycle 1: independent DEV adjudication and pre-held freeze

## Frozen research source

Exact research source d9781f91641009b2e744d1233b8359f68edaedc8 / tree 6729f52ed63589550c0b4b92bf0f3c90b34ab107, excluding this later receipt. No changes to four source files after this freeze:

- genesis2_trace_sets.py SHA-256 48d23e48e30b03b64daa7895e9867ca9e9deba98c5b149519e6cd099ebb7ed1d
- genesis2_trace_run.py SHA-256 e29355951828d049a4fb5c5d08c6a7475cef093e1e508acca05cadd3b4df2897
- genesis2_reference_innovations.py SHA-256 b536434e81de6baa326b8197505d6a3d3a6bb38b22cf3975e17b724a91a07967
- genesis2_reference_run.py SHA-256 d75da2ec2a26feb6e90b9d6221e92828263808b74323d30f9dd2c19348332ac7

The project remains on the Genesis I baseline in actual runtime; these are isolated research paths. Current DEV-only engineering controls 12 pass (including two independently reproduced W6 red-before/green-after defects); scoped Ruff and Bandit clean. No mandatory dependencies or production defaults changed.

## DEV results independently graded by W2

New masked 12 DEV (not held, all single-required), original corrected request methods:
- native v4 Top1/3 7/9, exact selected set 5/12, TP5 FP3 FN7 F1 .500; native gauge+trace Top1/3 7/11, exact6/12, TP6 FP3 FN6 F1 .571.
- old Genesis I competing Top1/3 2/8, exact1/12, TP7 FP11 FN5 F1 .467.
- new request spectrum forced Top1/3 1/2, exact1, F1 .125; independent set 1/2 exact0 F1 .095; joint OR 1/2 exact1, TP1 FP4 FN11 F1 .118, propagation edges TP0 FP3 FN61; local witness 1/3 exact0 F1 .069, directed edge TP10 FP6 FN51 F1 .260.
- Independent second hypothesis reference-local: independent set Top1/3/5 4/8/8, exact0, TP3 FP4 FN9 F1 .316; joint 4/8/8, exact1, TP5 FP8 FN7 root-set F1 .400, all-required recalled5/12. Directed paths TP20 FP7 FN41 F1 .455 (precision .741, recall .328), descriptive increase over old competing edge F1 .127 and request-local witness F1 .260 but worse overall root identification than v4.
- Source projection defect eliminated empty parent sentinel by aliasing. W2 correction preserved 74,662 confirmed explicit empty-parent entries across both W1/W4 projections; invalid initial run interrupted after two cases, never grade; corrected full 12 case population evaluated. W6 found and corrected nonoverlap and incomparable-support logic before meaningful DEV scoring.

Four specifically prior-exposed multi-required DEV (8 required roots, never new held):
- all new request-spectrum arms forced Top1 0/4, joint TP0 FP3 FN8 F1 0, local witness TP0 FP4 FN8. Native v4/native gauge+trace Top1 3/4 and TP3 FP0 FN5 F1 .545; old competing Top1 3/4 TP2 FP3 FN6 F1 .308. New path edges TP0 FP0 FN14, old TP0 FP2 FN14. Exact complete sets 0/4 for all.
- reference-local joint Top1/3/5 1/2/2, TP1 FP3 FN7 F1 .167, exact0/4, edges TP2 FP1 FN12 F1 .235; reference independent TP0. Representation exposes some local witnesses but still fails complete simultaneous-root localization.

Execution identities and resource costs:
- DEV original corrected 12 SHA f25feb58b3ede49358cee0c6381effd051cc8c2661344245512644c264139915; total all-method CPU 193.407s, shared trace CPU47.223s, process peak RSS 674,808 KiB. Classified 24,175/31,480 incident trace IDs; normal control symptom 115/11,096 classified.
- Exposed 4 original SHA 3565ff63917b90ef5763c58428111b0f8bf1b652472781993c5efee09bb62dc5; total27.995s, shared trace CPU4.184s, peak RSS403,860 KiB. Classified3,110/6,150 incident trace IDs.
- DEV reference-only 12 SHA 78c497dbfcbdcc2cdefcec80475b0ca0836decd2318465055064ba0cf92b9e67; total46.991s, shared reference CPU37.136s, RSS615,784KiB. 1,951 matched strata, 44 strong service occurrences across cases, all 31,480 observed incident trace IDs assessed for local evidence, seven answered joint.
- Exposed 4 reference-only SHA 0c39d2fa4d3631720bb622986e482abbabc7eb11f3d07b42eb47d4ff84b153f8; total6.595s, shared reference CPU4.171s, RSS388,696KiB. 261 matched strata, five strong service occurrences. Measured Linux processes, one CPU affinity, not deployment or standalone per-arm cause-serving memory.

## Freeze decision and falsification gate

Run both unchanged candidate families as separately reported arms on W2's nine calibration and twelve untouched new held cases. Independent custodian grades only after full prediction commitment. This is a preplanned falsification of the apparent DEV propagation improvement and root-quality tradeoff, not choosing weights/method on held outcomes. Do not adjust after CAL or HELD scoring. Root completeness, any-root, precision/recall/F1 and paths remain distinct. A propagation gain without adequate root set accuracy or observability does not qualify a default replacement. Even if held single-root or single-required traces improve, complete new multiple-root capability is **not established**, because the previous OPS-Lite eligible multi-required stratum is exhausted; the 4 replays are development and no new admitted multi-root source yet.

W6 caveats: observed-child boolean is not full topology or missing-child instrumentation completeness; matched-stratum local witness union includes background positive witness traces, not causal excess mass; known-status rate is conditional on observation, not general health or guaranteed unbiased missingness; lexical forced ties remain unsupported and abstention separate. Evidence root membership and temporal overlap do not establish causation. No external effects or authority. Promotion eligible false, production accepted false, independent external review false.
