# Lossless SMART token transitions

The earlier forecast path stored the base raw SMART inputs as signed integers, then converted them to float32 before comparing measurements. Distinct source integers can become the same float32 value. The optional `genesis35_exact_transitions` research helper compares exact source values before feature conversion, with matching rounded-token ablation and unchanged observation masks.

The neutral token is deliberately not interpreted as a physical timeout count. SMART raw encodings vary by device and firmware. Missing observations, model/epoch boundaries, and calendar gaps terminate contiguous evidence; numerical decreases are not assigned a physical cause. No future observation or failure label enters origin-time feature construction.

Independent arithmetic qualification used 36 locally generated sequences and 830 forecast origins. Both exact and rounded paths agreed with their literal chronological oracles on all 830 origins. Future-prefix invariance held on 340 controls per arm. The exact path recovered 162 immediate directions erased by rounding in these deliberately constructed controls; validity and exposure were identical. Six malformed cases and eleven positional-word bounds were checked separately. Nine authored regression methods passed.

A historical-only audit finds approximately 12% of observed SMART 188 transitions were erased by rounding; this is a small fraction of all valid adjacent observations. More precisely represented sensor information does not imply improved chronological failure prediction. No model deployment, certification or historical recall change is authorized by these arithmetic results. A separately frozen chronological comparison is required.

Primary background: [Seagate openSeaChest drive health guidance](https://github.com/Seagate/openSeaChest/wiki/Drive-Health-and-SMART), [Backblaze SMART measurement guidance](https://www.backblaze.com/blog/hard-drive-smart-stats/).
