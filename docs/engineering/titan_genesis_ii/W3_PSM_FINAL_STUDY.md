# Genesis II PSM low-latency experiment: scope-limited onset/cost gain, reject promotion

Frozen source 9ed62d500ae18fef9a6f37bb1f65836d5b27f86e (algorithm and predictor c2c41ab), held manifest 00eaff88a0e245088a4aa724f94466d6a077509b5e926f4e90fb9cc94f214894, W2 independent score receipt d77a1fb3a0225a3e11cd808c6891f8e1e9625fb3161d452f73c132c085ad2f1d. PSM eBay RANSynCoders CC BY4.0, pinned revision 948e61eb579815ff2a6bce721332d8220d59ca47. One pooled 25-channel operational stream, first 50,000 source-test minute rows predeclared label-blind, 12,207 positive points, 37,793 negative, 47 annotated events, full-source label timestamp match. Source-train labels absent; nominal reference only. No new SMD/NAB claims, no protected retuning, no source test remainder evaluated.

| Method | Point F1 | AP | Range VUS-PR w20/t250 | Point FPR | New event hits | Overlap hits | Outside starts | Duplicate starts | Strict event F1 | Median detected new-start delay (samples) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Marginal | .1600 | .5060 | .4286 | .00069 | 8/47 | 9/47 | 4 | 30 | .1798 | 29 |
| Dual Huber | .0776 | .3501 | .3214 | .00103 | 5/47 | 6/47 | 0 | 10 | .1613 | 97 |
| Multiquad | .0617 | .3656 | .3394 | .00024 | 4/47 | 5/47 | 1 | 6 | .1379 | 141 |
| Previous adaptive sequential | .0192 | .3272 | .3351 | .00984 | 1/47 | 1/47 | 2 | 0 | .0400 | 651 |
| Fixed conditional | .0869 | .3739 | .3475 | .03077 | 12/47 | 12/47 | 19 | 32 | .2182 | 52.5 |
| Primary fast reference | .0917 | .2729 | .2671 | .03538 | 23/47 | 24/47 | 67 | 46 | .2514 | 2 |
| Secondary identical score + gate | .1299 | .2729 | .2671 | .05183 | 21/47 | 25/47 | 32 | 13 | .3717 | 2 |

Full confusion counts, oracle operating-coordinate diagnostics, burden, costs, exact delay lists, carry-in and labels/prediction hashes in W2 receipt. Fast strict TP651 FP1337 TN36456 FN11556 vs dual TP494 FP39 TN37754 FN11713. Fast-reference primary and gate share identical score vector; q99 entry vs q90 release gate differs in point burden and duplicate/start outcomes. The gate does not improve AP/VUS, and loses two distinct new starts while increasing time in alert (3.976→5.886%). Strict arms q99 nominal reference calibration have 166 flagged calibration points vs gate409. No fairness claim of matched realized false-positive burden.

**Conditional delay medians concern different event sets.** Fast vs dual only four jointly hit events: paired median delta −8 samples, p90 +171.2 samples; fast-only19, dual-only1, neither23. Fast vs marginal seven joint hits, median paired delta0, p90+164.4. Fast vs old sequential just one shared event (delta−263), not a paired 651→2 improvement. Fast vs gate jointly hit21, paired median0; fast-only2. Exact conditional event-set denominators and order preserved.

Within this one stream, 35 chronological day-block empirical bootstrap, 4000 draws: fast strict vs dual F1 delta 95% [−.1029,+.1278] inconclusive; vs old adaptive sequential [.01489,+.16349]; vs marginal [−.15998,+.01118]. No between-machine/cross-system inference possible. Oracle diagnostics at FPR1%: fast recall3.47%, dual9.49%, marginal14.54%; at recall80% fast FPR79.16%, dual74.89%, marginal53.22%. These retrospective coordinates are not deployable operating points. Range VUS-PR local compatible w20/t250, not external leaderboard certification.

**Decision: reject promotion.** Useful actual event-hit gain vs baseline and faster conditional median delay in the new PSM archive, resource-only replay median standalone score CPU fast .263s vs dual .935 and seq3.409, exact vector parity and lower traced peak bytes. But ranking discrimination loses to the incumbent/strongest fixed simple baseline; false alerts and duplicates increase, point F1 gain vs dual inconclusive, and matched event latency not universally better. Preserve strongest incumbent, no field claim. Report scope and cost separately in W3_PSM_RESOURCE_SCOPE.md.

## Distinct next development-only study

Source bd193ab5ba2016296d5b0f40308e66e09b40a018. Same-channel level/AR innovation concurrence plus sustained level path, no PSM held data read or model retuning. New source DEV exact reference-only input; no labels and no efficacy claim. At strict nominal q99 all heads 111 calibration alerts, 16,667 DEV proxy rows: concurrence+level 2,787 flagged/98 starts; innovation-only 435/271; sustained-level 3,019/76. Fit .138s and joint computation of all three calibration+DEV heads .0814s (not independent per-head serving time). Three causal/structural controls pass; no synthetic field outcome. DEV receipt SHA 94672966ca4cd4afa05b890fb4c6da0c4ced881bd889e79aa999a87451a87a9a. New qualified/licensed data blocked for this cycle. Exact NAB 58/58 exposure roster SHA e1b549465873a958c2fc3d9ef1bae29b436557b2851786393b2ce69849a0ca6f; previous 34 calibration and 24 historical evaluation all counted exposed. No further held study or promotion.

Independent W6 review receipt SHA 89aba65a7887c9b070bdb8633adf4a030ef34b1c45a806907c3ee6d2d38f732a. All 350,000 frozen flags, seven confusion/onset/duplicate/carry/AP cells with independent tie-aware AP and event matching reproduced; same defined w20/t250 VUS implementation reproduced 7/7. No independent between-system population interval; local temporal-block uncertainty separately scoped. Calculation verification is not field qualification.

Expanded final independent W6 receipt W3_PSM_W6_FINAL_REVIEW.json SHA e19820dade2e36c419f6c14fe459163fdb039c2cfa3a2f94acb22182b91cc8d1 additionally reconstructs all six paired 1440-row/day block F1 intervals (35 groups, 4000 draws) and the six common-event delay comparisons. Original independent seven-arm receipt preserved separately. No promotion.
