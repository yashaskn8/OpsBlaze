from pathlib import Path

import numpy as np
import pytest

from scripts.qualify_omega_xiii_coldstart_development import CUT, assess, collect


def test_wrong_input_blocked_before_optional_parquet_decoder(tmp_path: Path):
    p = tmp_path / "not-february"
    p.write_bytes(b"not a research shard")
    with pytest.raises(ValueError, match="development file size mismatch"):
        collect(p)


def test_later_dev_labels_cannot_choose_referral_thresholds():
    n = 2000
    times = np.concatenate((np.full(n, CUT - 1), np.full(n, CUT)))
    warm = np.tile(
        np.concatenate([np.full(500, 0.1), np.array([0.8]), np.full(1499, -1.0)]), 2
    )
    prior = np.tile(np.concatenate([np.full(n - 1, 0.1), np.array([0.95])]), 2)
    labels = np.zeros(2 * n, dtype=bool)
    labels[0] = True
    labels[n + 1] = True
    a = assess(warm, prior, labels, times, 0)
    labels[n:] = ~labels[n:]
    b = assess(warm, prior, labels, times, 0)
    for k in ("1", "5", "10"):
        assert (
            a["budget_per_1000"][k]["fixed_thresholds"]
            == b["budget_per_1000"][k]["fixed_thresholds"]
        )
        assert (
            a["budget_per_1000"][k]["earlier_fit"]
            == b["budget_per_1000"][k]["earlier_fit"]
        )
    assert a["populations"]["later_development"]["hybrid_eligible"] == n
    assert a["populations"]["later_development"]["old_eligible"] == 501
