"""Explicit declaration and timestamp boundary for the research ranker.

A declaration is not authenticated, not a causal certificate, and cannot
establish independent sensor error or latent-input coverage by itself. A
qualified reviewer must substantiate these assumptions before interpretation.
"""

from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from scripts.genesis20_multiview_graph import MultiviewRanking, rank


@dataclass(frozen=True)
class DeclaredReplicateDesign:
    view_a_identity: str
    view_b_identity: str
    shared_input_ids: tuple[str, ...]
    provenance_reference: str
    independent_sensor_errors: bool
    complete_relevant_shared_inputs: bool
    stationary_linear_feed_forward: bool
    exogenous_additive_ar_disturbances: bool


@dataclass(frozen=True)
class ScopedRanking:
    hypotheses: MultiviewRanking
    design_status: str
    certified: bool = False


def _series(value):
    return (
        isinstance(value, np.ndarray)
        and value.ndim in (1, 2)
        and value.dtype.kind in "iuf"
        and len(value) <= 16384
        and (value.ndim == 1 or value.shape[1] <= 16)
    )


def _timestamps_valid(x, a, b, n):
    # A numeric order isn't a physical clock. Require actual identical regular
    # integer timestamps, after caller reconciles units and clock basis.
    series = (x, a, b)
    if not all(
        isinstance(t, np.ndarray)
        and t.ndim == 1
        and t.dtype.kind in "iu"
        and len(t) == n
        for t in series
    ):
        return False
    if n < 2 or not all(
        int(u) == int(v) == int(w) for u, v, w in zip(x, a, b, strict=True)
    ):
        return False
    # Python integers prevent wraparound in subtracting large signed integers.
    first = int(x[1]) - int(x[0])
    return first > 0 and all(int(v) - int(u) == first for u, v in pairwise(x))


def scoped_rank(
    x,
    a,
    b,
    *,
    timestamps,
    view_a_timestamps,
    view_b_timestamps,
    design=None,
    order=6,
):
    """Run the immutable numerical ranker only on explicitly declared designs.

    Validate bounded shape and clock equality; never infer sensor independence,
    complete shared driver coverage, or structural truth from declarations.
    """
    dim = (
        x.shape[1]
        if isinstance(x, np.ndarray) and x.ndim == 2 and x.shape[1] <= 16
        else 0
    )
    unresolved = MultiviewRanking(frozenset(), tuple(range(dim)))

    def reject(reason):
        return ScopedRanking(unresolved, reason)

    if type(order) is not int or not 1 <= order <= 12:
        return reject("invalid_order")
    if (
        not all(_series(z) for z in (x, a, b))
        or x.ndim != 2
        or a.shape != b.shape
        or len(a) != len(x)
    ):
        return reject("invalid_or_unbounded_shape")
    q = 1 if a.ndim == 1 else a.shape[1]
    if dim < 2 or q < 1 or dim + q > 16:
        return reject("invalid_or_unbounded_shape")
    if not _timestamps_valid(timestamps, view_a_timestamps, view_b_timestamps, len(x)):
        return reject("unresolved_sampling_or_alignment")
    if not isinstance(design, DeclaredReplicateDesign):
        return reject("unresolved_design")
    if not (
        all(
            isinstance(ref, str) and ref.strip()
            for ref in (
                design.view_a_identity,
                design.view_b_identity,
                design.provenance_reference,
            )
        )
        and design.view_a_identity.strip() != design.view_b_identity.strip()
        and isinstance(design.shared_input_ids, tuple)
        and len(design.shared_input_ids) == q
        and all(isinstance(i, str) and i.strip() for i in design.shared_input_ids)
        and len({i.strip() for i in design.shared_input_ids}) == q
        and design.independent_sensor_errors is True
        and design.complete_relevant_shared_inputs is True
        and design.stationary_linear_feed_forward is True
        and design.exogenous_additive_ar_disturbances is True
    ):
        return reject("unsupported_declared_design")
    if not all(np.isfinite(z).all() for z in (x, a, b)):
        return reject("missing_or_nonfinite_measurement")
    result = rank(x, a, b, order=order)
    return ScopedRanking(result, "conditional_on_unverified_declaration")
