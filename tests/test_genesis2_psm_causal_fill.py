import numpy as np

from scripts.predict_genesis2_fast_reference import causal_fill


def test_fill_no_future_or_row_exclusion():
    raw = np.array([[1., np.nan], [np.nan, 5.], [2., np.nan], [np.nan, 6.]])
    expected = np.array([[1., 3.], [1., 5.], [2., 5.], [2., 6.]])
    initial = np.array([0., 3.])
    np.testing.assert_array_equal(causal_fill(raw, initial), expected)
    np.testing.assert_array_equal(causal_fill(raw[:2], initial), expected[:2])
