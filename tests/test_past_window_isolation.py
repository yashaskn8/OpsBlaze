from pathlib import Path

import numpy as np
import pytest

from backend.evaluation.normal_subspace import NormalSubspace
from backend.evaluation.past_window_isolation import (
    fit_isolation,
    isolation_scores,
    past_view,
)
from scripts.predict_normal_isolation import load


def history():
    t = np.arange(300, dtype=float)
    return np.column_stack((np.sin(t / 13), np.ones_like(t), np.cos(t / 31)))


def test_window_features_match_independent_loop_and_do_not_consume_later_values():
    x = history()
    control = NormalSubspace.fit(x)
    view = past_view(x[:30], control)
    z = np.clip((x[:30] - control.median) / control.scale, -8, 8)
    for i in range(30):
        past = z[max(0, i - 7):i + 1]
        deltas = np.diff(z[max(0, i - 8):i + 1], axis=0)
        expected = np.r_[z[i], past.mean(axis=0), np.abs(deltas).mean(axis=0) if len(deltas) else np.zeros(3)]
        np.testing.assert_allclose(view[i], expected, atol=1e-7)
    np.testing.assert_array_equal(view[:11], past_view(x[:11], control))


def test_prefix_predictions_are_finite_with_constant_channels_and_deterministic():
    x = history()
    c = NormalSubspace.fit(x)
    first = fit_isolation(x, c)
    second = fit_isolation(x, c)
    pred = isolation_scores(x[:20], c, first)
    assert np.isfinite(pred).all()
    np.testing.assert_array_equal(pred, isolation_scores(x[:20], c, second))
    np.testing.assert_array_equal(pred[:4], isolation_scores(x[:4], c, first))
    assert first.n_jobs == 1 and first.max_samples_ == 256


@pytest.mark.parametrize("values", [np.array([[np.nan, 0., 2.]]), np.array([[1., 2.]]),
                                    np.array([[np.inf, 0., 0.]]), np.zeros((50_001, 3))])
def test_invalid_missing_or_unbounded_rows_are_not_imputed(values):
    with pytest.raises(ValueError):
        past_view(values, NormalSubspace.fit(history()))


def test_unverified_even_correctly_shaped_data_never_reaches_parsing(tmp_path: Path):
    p = tmp_path / "matrix.txt"
    p.write_text("1,2,3\n")
    with pytest.raises(ValueError, match="pinned"):
        load(tmp_path, p.name, "0" * 40)


def test_parser_reads_the_same_immutable_bytes_as_the_receipt(tmp_path, monkeypatch):
    import hashlib

    from scripts import predict_normal_isolation as runner

    payload = ((",".join(["1"] * 38) + "\n") * 384).encode()
    path = tmp_path / "verified.csv"
    path.write_bytes(payload)
    oid = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload,
                       usedforsecurity=False).hexdigest()
    native = np.loadtxt
    def replacing(stream, **kwargs):
        path.write_bytes(payload.replace(b"1", b"0"))
        return native(stream, **kwargs)
    monkeypatch.setattr(runner.np, "loadtxt", replacing)
    matrix, strong = runner.load(tmp_path, path.name, oid)
    assert strong == hashlib.sha256(payload).hexdigest()
    assert matrix.shape == (384, 38) and (matrix == 1).all()
