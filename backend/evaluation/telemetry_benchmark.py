"""Causal anomaly baseline and offline service-ranking benchmark (no effects)."""

import math
from collections import deque
from itertools import pairwise
from statistics import median

MAX_SAMPLES = 10000
MAX_SERVICES = 128


class MetricScoreOverflow(ValueError):
    """A finite series exceeded the scorer's numeric range."""


def finite(value):
    try:
        t = type(value)
        return (t is float or t is int) and math.isfinite(value)
    except OverflowError:
        return False


def _all_finite_numbers(values: list) -> bool:
    """Fast C-accelerated finite-numeric list check rejecting bool/str/None/NaN/Inf."""
    try:
        for v in values:
            t = type(v)
            if t is not float and t is not int:
                return False
        return all(map(math.isfinite, values))
    except (TypeError, OverflowError):
        return False


def _sliding_window_min(values: list[float], k: int) -> list[tuple[int, float]]:
    """O(N) monotonic-deque sliding-window minimum with zero slice allocations."""
    n = len(values)
    if k <= 1:
        return [(i, values[i]) for i in range(n)]
    dq: deque[int] = deque()
    out: list[tuple[int, float]] = []
    for i, v in enumerate(values):
        while dq and values[dq[-1]] >= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - k:
            dq.popleft()
        if i >= k - 1:
            out.append((i - k + 1, values[dq[0]]))
    return out


def causal_scores(values, *, window=60, floor=1e-6):
    """Compare each sample only with the preceding window; never use future values."""
    if (not isinstance(values, list) or not 1 <= len(values) <= MAX_SAMPLES
            or type(window) is not int or not 3 <= window <= 256
            or not finite(floor) or floor <= 0 or any(not finite(v) for v in values)):
        raise ValueError("invalid series or detector configuration")
    scores = []
    for i, value in enumerate(values):
        if i < window:
            scores.append(None)
            continue
        history = values[i - window:i]
        center = median(history)
        if not finite(center):
            raise MetricScoreOverflow("nonfinite anomaly center")
        scale = max(1.4826 * median(abs(v - center) for v in history), floor)
        # Finite input values do not guarantee representable intermediate
        # arithmetic. Dividing by an overflowed scale silently yields 0,
        # which can incorrectly clear an unscorable monitoring observation.
        if not finite(scale):
            raise MetricScoreOverflow("nonfinite anomaly scale")
        score = abs(value - center) / scale
        if not finite(score):
            raise MetricScoreOverflow("nonfinite anomaly score")
        scores.append(score)
    return scores


def anomaly_metrics(values, labels, *, window=60, threshold=6.0, floor=1e-6):
    """Point-level benchmark, excluding warm-up, not NAB's event-window score."""
    if (not isinstance(labels, list) or len(labels) != len(values)
            or any(type(v) is not bool for v in labels) or not finite(threshold) or threshold <= 0):
        raise ValueError("invalid anomaly labels or threshold")
    scores = causal_scores(values, window=window, floor=floor)
    pairs = [(score >= threshold, label) for score, label in zip(scores, labels, strict=True) if score is not None]
    if not pairs:
        raise ValueError("no samples after warm-up")
    tp = sum(pred and label for pred, label in pairs)
    fp = sum(pred and not label for pred, label in pairs)
    fn = sum(not pred and label for pred, label in pairs)
    tn = len(pairs) - tp - fp - fn
    return {"scope": "POINT_LEVEL_OFFLINE", "evaluated": len(pairs), "warmup": len(values) - len(pairs),
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None}


def _validate_ranking_series(series, *, onset, window, horizon, floor):
    if (not isinstance(series, dict) or not 1 <= len(series) <= MAX_SERVICES
            or type(onset) is not int or type(window) is not int or not 3 <= window <= 256
            or not window <= onset <= MAX_SAMPLES or type(horizon) is not int or not 1 <= horizon <= 256
            or not finite(floor) or floor <= 0):
        raise ValueError("invalid ranking configuration")
    for name, values in series.items():
        if (not isinstance(name, str) or not 1 <= len(name) <= 128 or not name.isprintable()
                or not isinstance(values, list) or not onset + horizon <= len(values) <= MAX_SAMPLES
                or any(not finite(v) for v in values)):
            raise ValueError("invalid candidate series")


def service_scores(series, *, onset, window=60, horizon=30, floor=1e-6):
    """Rank by maximum fixed-pre-onset robust deviation; association, not causality."""
    _validate_ranking_series(series, onset=onset, window=window, horizon=horizon, floor=floor)
    scores = {}
    for name, values in series.items():
        baseline = values[onset - window:onset]
        center = median(baseline)
        if not finite(center):
            raise MetricScoreOverflow("nonfinite ranking center")
        scale = max(1.4826 * median(abs(v - center) for v in baseline), floor)
        if not finite(scale):
            raise MetricScoreOverflow("nonfinite ranking scale")
        score = max(abs(v - center) / scale for v in values[onset:onset + horizon])
        if not finite(score):
            raise MetricScoreOverflow("nonfinite ranking score")
        scores[name] = score
    return scores


def rank_services(series, **options):
    scores = service_scores(series, **options)
    return sorted(scores, key=lambda name: (-scores[name], name))


def rank_dependency_services(series, dependencies, **options):
    """Compare a fixed anomaly baseline with one-hop caller evidence.

    Each edge is [caller, dependency]. Only anomalous dependencies receive
    support, and repeated paths/cycles cannot amplify scores recursively.
    """
    scores = service_scores(series, **options)
    if len({len(values) for values in series.values()}) != 1:
        raise ValueError("dependency ranking requires equal-length series")
    if not isinstance(dependencies, list) or len(dependencies) > MAX_SERVICES * (MAX_SERVICES - 1):
        raise ValueError("invalid dependency graph")
    callers = {name: set() for name in scores}
    for edge in dependencies:
        if (not isinstance(edge, list) or len(edge) != 2
                or any(not isinstance(name, str) or name not in scores for name in edge)):
            raise ValueError("unknown dependency endpoint")
        caller, dependency = edge
        if caller == dependency or caller in callers[dependency]:
            raise ValueError("duplicate or self dependency")
        callers[dependency].add(caller)
    baseline = sorted(scores, key=lambda name: (-scores[name], name))
    peak = max(scores.values()) or 1
    adjusted = {}
    for name, score in scores.items():
        support = max((scores[caller] / peak for caller in callers[name]
                       if scores[caller] >= 6), default=0.0) if score >= 6 else 0.0
        adjusted[name] = score / peak + 0.5 * support
    return {"baseline": baseline,
            "dependency_aware": sorted(scores, key=lambda name: (-adjusted[name], -scores[name], name))}



def temporal_scores(series, *, onset, persistence, threshold, relative_floor,
                           window=60, horizon=30, floor=1e-6):
    """Experimental offline ranking of sustained deviations, not causal proof.

    Preserve the frozen peak-deviation baseline. Require a declared number
    of consecutive anomalous samples and a declared relative noise floor.
    These experimental parameters must be frozen before scoring. Earlier
    sustained changes receive a bounded preference within the same horizon.
    """
    _validate_ranking_series(series, onset=onset, window=window, horizon=horizon, floor=floor)
    if (type(persistence) is not int or not 1 <= persistence <= horizon
            or not finite(threshold) or threshold <= 0
            or not finite(relative_floor) or not 0 <= relative_floor <= 1):
        raise ValueError("invalid temporal ranking policy")
    if len({len(values) for values in series.values()}) != 1:
        raise ValueError("temporal ranking requires equal-length series")
    ranked = {}
    for name, values in series.items():
        baseline = values[onset - window:onset]
        center = median(baseline)
        scale = max(1.4826 * median(abs(v - center) for v in baseline),
                    relative_floor * median(abs(v) for v in baseline), floor)
        if not finite(center) or not finite(scale):
            raise MetricScoreOverflow("nonfinite temporal baseline")
        deviations = [abs(v - center) / scale for v in values[onset:onset + horizon]]
        if any(not finite(value) for value in deviations):
            raise MetricScoreOverflow("nonfinite temporal score")
        sustained = [(i, min(deviations[i:i + persistence]))
                     for i in range(horizon - persistence + 1)
                     if min(deviations[i:i + persistence]) >= threshold]
        if not sustained:
            continue
        first = sustained[0][0]
        peak = max(score for _, score in sustained)
        ranked[name] = (peak / (1 + first / horizon), first)
    return ranked


def rank_temporal_services(series, **options):
    ranked = temporal_scores(series, **options)
    return sorted(ranked, key=lambda name: (-ranked[name][0], ranked[name][1], name))


def _sorted_quantile(ordered: list[float], q: float) -> float:
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(ordered[lo])
    return float(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo))


def quantile_linear(values, q):
    """Deterministic linear-interpolated empirical quantile over finite values."""
    if not values or not 0.0 <= q <= 1.0:
        raise ValueError("quantile requires nonempty values and q in [0, 1]")
    return _sorted_quantile(sorted(values), q)


def _directional_shift_score(deltas, offsets, *, persistence, threshold, scale,
                             base_mag, early_weight, early_horizon):
    windows = [
        i for i in range(len(deltas) - persistence + 1)
        if offsets[i + persistence - 1] - offsets[i] == persistence - 1
    ]
    best = (0.0, offsets[-1] + 1)
    for direction in (1, -1):
        shift = [max(0.0, direction * delta) for delta in deltas]
        devs = [delta / scale for delta in shift]
        roll = [(offsets[i], min(devs[i:i + persistence])) for i in windows]
        sustained = max((value for _, value in roll), default=0.0)
        if sustained < threshold:
            continue
        start = next(t for t, value in roll if value >= max(threshold, 0.35 * sustained))
        typical = median(shift)
        magnitude = (
            math.log1p(typical / scale)
            + 0.6 * math.log1p(quantile_linear(devs, 0.75))
            + 0.4 * math.log1p(sustained)
            + 1.5 * math.log1p((typical / base_mag) * 10.0)
        )
        score = magnitude / (1.0 + early_weight * min(start, early_horizon) / early_horizon)
        if not finite(score):
            raise MetricScoreOverflow("nonfinite directional-shift score")
        if (score, -start) > (best[0], -best[1]):
            best = (score, start)
    return best


def sustained_shift_indicator_score(
    pre, post, *, persistence=5, threshold=3.5, relative_floor=0.05,
    floor=1e-6, early_weight=0.45, early_horizon=60, post_offsets=None,
    directional_shift=False, persistence_mask=False,
):
    """Score one pre/post pair using robust scale, sustained shift and onset earliness.

    Never zero-fills missing points, uses future-blind baseline dispersion
    (max of IQR/1.349, 1.4826*MAD, and a relative baseline floor), rewards sustained
    post-onset magnitude over isolated spikes, and applies bounded earliness precedence.
    Optional second offsets require genuinely consecutive samples and measure onset in time.
    Directional scoring requires sustained deviation on one side of the baseline.
    Persistence masking excludes isolated deviations from magnitude, not from the input grid.
    """
    if (not isinstance(pre, list) or not isinstance(post, list)
            or len(pre) < 3 or len(post) < 1
            or len(pre) + len(post) > MAX_SAMPLES
            or not _all_finite_numbers(pre) or not _all_finite_numbers(post)):
        raise ValueError("invalid pre/post indicator series")
    if (type(persistence) is not int or persistence < 1
            or not finite(threshold) or threshold <= 0
            or not finite(relative_floor) or not 0 <= relative_floor <= 1
            or not finite(floor) or floor <= 0
            or not finite(early_weight) or early_weight < 0
            or type(early_horizon) is not int or early_horizon < 1
            or type(directional_shift) is not bool
            or type(persistence_mask) is not bool
            or (persistence_mask and (post_offsets is None or directional_shift))):
        raise ValueError("invalid sustained-shift policy")

    sorted_pre = sorted(pre)
    n_pre = len(sorted_pre)
    mid_pre = n_pre // 2
    center = float(sorted_pre[mid_pre]) if (n_pre & 1) else 0.5 * (sorted_pre[mid_pre - 1] + sorted_pre[mid_pre])
    mad = 1.4826 * _sorted_quantile(sorted(abs(v - center) for v in pre), 0.5)
    iqr = (_sorted_quantile(sorted_pre, 0.75) - _sorted_quantile(sorted_pre, 0.25)) / 1.349
    sorted_abs = sorted(abs(v) for v in pre)
    base_mag = max(
        _sorted_quantile(sorted_abs, 0.5),
        abs(center),
        iqr,
        mad,
        _sorted_quantile(sorted_abs, 0.75),
        floor,
    )
    scale = max(iqr, mad, relative_floor * base_mag, floor)
    deltas = [v - center for v in post]
    if not (math.isfinite(center) and math.isfinite(scale) and math.isfinite(base_mag) and all(map(math.isfinite, deltas))):
        raise MetricScoreOverflow("nonfinite sustained-shift intermediates")

    if post_offsets is not None and (
            not isinstance(post_offsets, list) or len(post_offsets) != len(post)
            or any(type(t) is not int or not 0 <= t < MAX_SAMPLES for t in post_offsets)
            or any(b <= a for a, b in pairwise(post_offsets))):
        raise ValueError("invalid post-sample offsets")
    if directional_shift:
        return _directional_shift_score(
            deltas, range(len(post)) if post_offsets is None else post_offsets,
            persistence=persistence, threshold=threshold, scale=scale, base_mag=base_mag,
            early_weight=early_weight, early_horizon=early_horizon,
        )
    inv_scale = 1.0 / scale
    devs = [abs(v) * inv_scale for v in deltas]
    if not all(map(math.isfinite, devs)):
        raise MetricScoreOverflow("nonfinite sustained-shift deviations")
    if post_offsets is not None:
        k = persistence
        roll = [(post_offsets[i], min(devs[i:i + k])) for i in range(len(devs) - k + 1)
                if post_offsets[i + k - 1] - post_offsets[i] == k - 1]
        if not roll or max(v for _, v in roll) < threshold:
            return (0.0, post_offsets[-1] + 1)
    else:
        k = min(persistence, len(devs))
        roll = _sliding_window_min(devs, k)
    sustained = max(v for _, v in roll)
    if persistence_mask:
        indices = {stamp: i for i, stamp in enumerate(post_offsets)}
        boundaries = [0] * (len(post) + 1)
        for stamp, deviation in roll:
            if deviation >= threshold:
                i = indices[stamp]
                boundaries[i] += 1
                boundaries[i + persistence] -= 1
        depth = 0
        retained = []
        for i, value in enumerate(post):
            depth += boundaries[i]
            if depth:
                retained.append(value)
        post = retained
        devs = [abs(v - center) / scale for v in post]
    med_post = median(post)
    med_shift = abs(med_post - center) / scale
    q75_dev = quantile_linear(devs, 0.75)
    rel_shift = abs(med_post - center) / base_mag
    onset_thresh = max(threshold, 0.35 * sustained)
    first_idx = next((i for i, val in roll if val >= onset_thresh), len(roll))
    earliness = 1.0 / (1.0 + early_weight * (min(first_idx, early_horizon) / early_horizon))
    magnitude = (
        math.log1p(med_shift)
        + 0.6 * math.log1p(q75_dev)
        + 0.4 * math.log1p(sustained)
        + 1.5 * math.log1p(rel_shift * 10.0)
    )
    score = magnitude * earliness
    if not finite(score):
        raise MetricScoreOverflow("nonfinite sustained-shift score")
    return (score, first_idx)


def sustained_shift_scores(series, *, onset, window=600, horizon=600, **policy):
    """Causal pre/post split scoring over aligned equal-length indicator series."""
    if (not isinstance(series, dict) or not 1 <= len(series) <= MAX_SERVICES
            or type(onset) is not int or type(window) is not int or not 3 <= window <= MAX_SAMPLES
            or not window <= onset <= MAX_SAMPLES
            or type(horizon) is not int or not 1 <= horizon <= MAX_SAMPLES):
        raise ValueError("invalid sustained-shift ranking configuration")
    if len({len(values) for values in series.values()}) != 1:
        raise ValueError("sustained-shift ranking requires equal-length series")
    ranked = {}
    for name, values in series.items():
        if (not isinstance(name, str) or not 1 <= len(name) <= 128 or not name.isprintable()
                or not isinstance(values, list) or not onset + horizon <= len(values) <= MAX_SAMPLES):
            raise ValueError("invalid candidate series")
        result = sustained_shift_indicator_score(
            values[onset - window:onset], values[onset:onset + horizon], **policy,
        )
        if result[0] > 0.0:
            ranked[name] = result
    return ranked


def rank_sustained_shift_services(series, **options):
    ranked = sustained_shift_scores(series, **options)
    return sorted(ranked, key=lambda name: (-ranked[name][0], ranked[name][1], name))


def dependency_sustained_shift_scores(
    series,
    dependencies,
    *,
    onset,
    window=600,
    horizon=600,
    dep_weight=0.35,
    min_score=0.0,
    min_margin=0.0,
    **policy,
):
    """Combine sustained-shift scoring with explicit source-bound call dependencies.

    Each edge in ``dependencies`` is ``[caller, dependency]``. Anomalous callers
    corroborate an anomalous downstream dependency (especially when the dependency
    degrades no later than the caller). Cycles never amplify recursively and
    healthy dependencies receive zero support. Returns empty dict on abstention.
    """
    if (
        not finite(dep_weight) or not 0.0 <= dep_weight <= 2.0
        or not finite(min_score) or min_score < 0.0
        or not finite(min_margin) or not 0.0 <= min_margin <= 1.0
    ):
        raise ValueError("invalid dependency sustained-shift policy")
    base = sustained_shift_scores(series, onset=onset, window=window, horizon=horizon, **policy)
    if not isinstance(dependencies, list) or len(dependencies) > MAX_SERVICES * (MAX_SERVICES - 1):
        raise ValueError("invalid dependency graph")
    callers = {name: set() for name in series}
    callees = {name: set() for name in series}
    for edge in dependencies:
        if (
            not isinstance(edge, list) or len(edge) != 2
            or any(not isinstance(name, str) or name not in series for name in edge)
        ):
            raise ValueError("unknown dependency endpoint")
        caller, dependency = edge
        if caller == dependency or caller in callers[dependency]:
            raise ValueError("duplicate or self dependency")
        callers[dependency].add(caller)
        callees[caller].add(dependency)
    if not base:
        return {}
    peak = max(score for score, _ in base.values())
    if peak < min_score or peak <= 0.0:
        return {}
    adjusted = {}
    for name, (score, first_idx) in base.items():
        support = 0.0
        if callers[name]:
            corroborations = [
                (base[caller][0] / peak) * (1.0 if first_idx <= base[caller][1] + 2 else 0.75)
                for caller in callers[name]
                if caller in base
            ]
            if corroborations:
                # Bounded multi-caller corroboration (capped at 1.5x max single caller)
                support = min(1.5, max(corroborations) + 0.2 * (len(corroborations) - 1))
        downstream_penalty = 0.0
        if callees[name]:
            explained = [
                (base[dep][0] / peak) * (1.0 if base[dep][1] <= first_idx + 2 else 0.5)
                for dep in callees[name]
                if dep in base
            ]
            if explained:
                downstream_penalty = 0.25 * dep_weight * max(explained)
        adj_score = max(1e-9, (score / peak) + dep_weight * support - downstream_penalty)
        adjusted[name] = (adj_score, first_idx)
    if min_margin > 0.0 and len(adjusted) >= 2:
        ordered = sorted(adjusted, key=lambda n: (-adjusted[n][0], adjusted[n][1], n))
        s0, s1 = adjusted[ordered[0]][0], adjusted[ordered[1]][0]
        if s0 <= 0.0 or (s0 - s1) / s0 < min_margin:
            return {}
    return adjusted


def rank_dependency_sustained_shift_services(series, dependencies, **options):
    ranked = dependency_sustained_shift_scores(series, dependencies, **options)
    return sorted(ranked, key=lambda name: (-ranked[name][0], ranked[name][1], name))


def rank_metrics(oracle, predictions):
    """Exact case coverage, one independently supplied root service per case."""
    if (not isinstance(oracle, dict) or not isinstance(predictions, dict)
            or not 1 <= len(oracle) <= 10000 or set(oracle) != set(predictions)):
        raise ValueError("incomplete or unrelated root-cause cases")
    ranks = []
    for key, root in oracle.items():
        candidates = predictions[key]
        if (not isinstance(key, str) or not isinstance(root, str) or not root
                or not isinstance(candidates, list) or len(candidates) > MAX_SERVICES
                or any(not isinstance(v, str) or not v for v in candidates)
                or len(set(candidates)) != len(candidates)):
            raise ValueError("invalid oracle or ranked candidate list")
        ranks.append(candidates.index(root) + 1 if root in candidates else None)
    finite_ranks = sorted(rank for rank in ranks if rank is not None)
    return {"scope": "OFFLINE_SERVICE_RANKING", "cases": len(ranks), "promotion_eligible": False,
            **{f"top_{k}": sum(rank is not None and rank <= k for rank in ranks) / len(ranks) for k in (1, 3, 5)},
            "mrr": sum(1 / rank for rank in ranks if rank is not None) / len(ranks),
            "median_rank": median(finite_ranks) if len(finite_ranks) == len(ranks) else None,
            "missing_root": sum(rank is None for rank in ranks)}
