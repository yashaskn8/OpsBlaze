"""An index must exactly preserve the unindexed public reader's incident assignment."""
from itertools import permutations
from math import inf, nan
from random import Random

import pytest

from scripts.incident_windows import IncidentWindowIndex


def test_closed_endpoint_ties_duplicate_incidents_reverse_rows_and_catalog_order():
    for catalog in permutations(((0., 2., 4.), (2., 4., 6.), (2., 4., 6.), (5., 7., 9.))):
        index = IncidentWindowIndex(catalog)
        for t in (inf, 9., 6., 5., 4., 2., 0., -1., nan, -inf):
            assert index.matches(t) == tuple((i, w) for i, w in enumerate(catalog) if w[0] <= t <= w[2])


def test_irregular_gaps_and_overlapping_windows_match_direct_scan():
    rng = Random(881)
    for count in (0, 1, 11, 96):
        catalog = [(t-7., t, t+4.) for t in rng.choices(range(200), k=count)]
        index = IncidentWindowIndex(catalog)
        for t in rng.choices(range(-8, 207), k=350):
            assert index.matches(t) == tuple((i, w) for i, w in enumerate(catalog) if w[0] <= t <= w[2])


@pytest.mark.parametrize("windows", [[(1., 0., 2.)], [(0., nan, 2.)], [(0., 2., 7.), (1., 3., 5.)]])
def test_rejects_malformed_or_unsupported_window_contracts(windows):
    with pytest.raises(ValueError):
        IncidentWindowIndex(windows)
