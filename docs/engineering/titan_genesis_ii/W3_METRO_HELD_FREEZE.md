# MetroPT3 held freeze, before independent provider report adjudication

Frozen source 761143caf607120a2bdae10af0bd0fe3017f1f04, input SHA 481d012528227ad79ba26474066f5b2f0866eb111d756f6e881a2808a41704c3, prediction manifest SHA a853bab6f2ad00ff44c8eb0268e2b71ab5146b22ffda7e162e36aed65d723277. W2 requested release only after recorded configuration freeze; all 26,520 original chronology bins × 7 methods; 21,938 observed, 4,582 missing with explicit shared Boolean mask, 190 contiguous observed segments and no partial rows. No absolute timestamps or provider failure labels in input. Fixed 600-second right-end causal aggregate, not original ten-second raw cadence. Entire post-reference chronology (1,302,098 raw delivered test records), no outcome-dependent crop. All 26,520 full-grid rows retained; missing zero sentinel and flags=false only with separate observed mask.

Common first-calendar-month reference: longest complete fit span [171,583), 412 bins out of candidate 2,784 grid/2,432 observed. 2,020 other observed bins excluded only from fitting (not held) to avoid invented temporal joins; explicitly limited regime representation. Calibration next 1,392 grid/1,151 observed, 7 segments; all arms strict q99 exactly 11 calibration flags. Every method receives identical features and masks. Test segment gaps reset states; no missing telemetry considered observed negative evidence.

| Arm | Held flagged points, truth unknown | Held starts, truth unknown | Fit+cal/test CPU s | Peak traced bytes |
|---|---:|---:|---:|---:|
| Marginal | 15473 | 997 | .852 | 975793 |
| Dual Huber | 9957 | 1249 | 1.876 | 845117 |
| Prior adaptive sequential | 10877 | 642 | 4.016 | 1435668 |
| Fast reference | 4836 | 279 | .292 | 2348388 |
| New onset-only | 4576 | 2214 | .266 | 1774760 |
| New repeat-only | 8091 | 1061 | .447 | 1774760 |
| Primary joint early confirmation | 5919 | 1164 | .360 | 1774760 |

Counts are **unlabeled referral burden**, not verified false alerts or classification accuracy. New-head timing includes joint all-three-head projection and score, not standalone each-head cost. Deterministic traced rerun reproduced every score/flag and threshold; untraced fit and calibration+test separately in manifest. W2 may now acquire company-reported failure intervals, nonexhaustive labels. No held retuning/re-prediction and no promotion decision prior to independent scoring.
