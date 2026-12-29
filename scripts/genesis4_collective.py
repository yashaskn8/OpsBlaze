"""Offline grouped evidence synthesis. All outputs are research-only referral scores."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from math import asinh, hypot, isfinite, log1p

import numpy as np
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold

ROLES = ("displacement", "persistence", "change")
MAX_ROWS = 4096
MAX_FAMILIES = 12


@dataclass(frozen=True)
class Observation:
    ref: str
    family: str
    source: str
    dependency: str
    t: float
    value: float | None
    baseline: float
    scale: float
    unit: str
    quality: float = 1.0
    uncertainty: float = 0.0
    available_at: float | None = None


@dataclass(frozen=True)
class Window:
    as_of: float
    observations: tuple[Observation, ...]


def _admit(window):
    if not isfinite(window.as_of) or len(window.observations) > MAX_ROWS:
        raise ValueError("invalid cutoff or observation budget")
    refs = {}
    for row in window.observations:
        if not isfinite(row.t) or (row.available_at is not None and not isfinite(row.available_at)):
            raise ValueError("time must be finite")
        if row.t > window.as_of or (row.available_at is not None and row.available_at > window.as_of):
            continue
        if any(not isinstance(x, str) or not 1 <= len(x) <= 256
               for x in (row.ref, row.family, row.source, row.dependency, row.unit)):
            raise ValueError("invalid evidence identity or unit")
        if (not all(map(isfinite, (row.baseline, row.scale, row.quality, row.uncertainty)))
                or row.scale <= 0 or row.uncertainty < 0 or not 0 <= row.quality <= 1):
            raise ValueError("invalid baseline, scale, quality or uncertainty")
        if row.value is not None and not isfinite(row.value):
            raise ValueError("invalid value, use None for missing")
        if row.ref in refs and refs[row.ref] != row:
            raise ValueError("conflicting evidence reference")
        refs[row.ref] = row
    return sorted(refs.values(), key=lambda r: (r.family, r.source, r.unit, r.t, r.ref))


def _standardized(r):
    if r.value is None:
        return None
    z = (r.value - r.baseline) / r.scale
    if not isfinite(z):
        raise ValueError("standardization overflow")
    return z


class _Evidence:
    """Within-stream temporal operators, then one envelope per declared upstream lineage."""

    def __init__(self, window):
        self.cutoff = window.as_of
        self.rows = _admit(window)
        self.counts = defaultdict(Counter)
        self.by_family = defaultdict(dict)
        streams = defaultdict(dict)
        for row in self.rows:
            counts = self.counts[row.family]
            counts["seen"] += 1
            z = _standardized(row)
            if z is None or row.quality == 0:
                counts["missing"] += 1
                continue
            # Compress extreme tails only in the model. The card retains the signed raw residual.
            strength = asinh(z) * row.quality / hypot(1, row.uncertainty / row.scale)
            key = (row.family, row.dependency, row.source, row.unit)
            samples = streams[key].setdefault(row.t, set())
            samples.add(strength)
        for (family, dependency, _, _), points in streams.items():
            # Multiple inconsistent observations of the same stream at the same time
            # are ambiguous. A new reference does not resolve the discrepancy.
            ordered = sorted((t, next(iter(values))) for t, values in points.items() if len(values) == 1)
            if not ordered:
                continue
            t, z = np.array(ordered).T
            levels = [(max(0., z.max()), max(0., -z.min()))]
            if len(t) > 1:
                span = float(t[-1]) - float(t[0])
                if not isfinite(span):
                    raise ValueError("time span out of range")
                dt = np.diff(t) / span
                sustained = float(dt @ (0.5 * (z[:-1] + z[1:])))
                change = z[-1] - z[0]
                levels.extend([(max(0., s), max(0., -s)) for s in (sustained, change)])
            packet = self.by_family[family].setdefault(dependency, np.zeros((3, 4)))
            age = max(0., window.as_of - t[-1])
            for i, (pos, neg) in enumerate(levels):
                # Presence and recency share the cited stream's upstream identity.
                packet[i] = np.maximum(packet[i], (pos, neg, 1., 1. / (1. + log1p(age))))

    def view(self, families):
        # Share the available evidence mass of a common lineage across its families.
        # Dropping a family recomputes this share before any model is refit.
        owners = Counter(d for f in families for d in self.by_family.get(f, {}))
        features = np.zeros((len(families), 3, 6))
        lineages = {}
        for i, family in enumerate(families):
            counts = self.counts.get(family, {})
            for dep, packet in self.by_family.get(family, {}).items():
                features[i, :, :2] = np.maximum(features[i, :, :2], packet[:, :2] / owners[dep])
                features[i, :, 2:4] = np.maximum(features[i, :, 2:4], packet[:, 2:4])
                lineages[dep] = np.maximum(lineages.get(dep, 0.), packet[:, :2].max(axis=1))
            features[i, :, 4] = counts.get("missing", 0) / max(1, counts.get("seen", 0))
            features[i, :, 5] = float(bool(counts))
        # A repeated role or family can never contribute a second independent parent.
        values = np.array(list(lineages.values()))
        pairs = np.partition(values, -2, axis=0)[-2] if len(values) >= 2 else np.zeros(3)
        return features, pairs


@dataclass
class _Linear:
    coef: np.ndarray
    intercept: float

    def raw(self, x):
        return x @ self.coef + self.intercept


def _learn(x, y, available):
    x, y = x[available], y[available]
    if len(np.unique(y)) < 2:
        # No class contrast can be learned from this role/fold.
        return _Linear(np.zeros(x.shape[1]), 0.)
    est = LogisticRegression(C=1., class_weight="balanced", solver="liblinear",
                             random_state=0, max_iter=300).fit(x, y)
    return _Linear(est.coef_[0], float(est.intercept_[0]))


def _inputs(x, pairs, role_ids):
    active = x[:, :, role_ids, 2].any(axis=(1, 2))
    data = x[:, :, role_ids, :].reshape(len(x), -1)
    return np.column_stack([data, pairs[:, role_ids]]), active


def _crossfit(x, y, active, splits):
    oof = np.zeros(len(y))
    for train, val in splits:
        base = _learn(x[train], y[train], active[train])
        oof[val] = np.where(active[val], base.raw(x[val]), 0.)
    return _learn(x, y, active), oof


def _stack_data(logits, masks, pairs, ids):
    return np.column_stack([logits[:, ids], masks[:, ids], pairs[:, ids]])


class _Stack:
    def __init__(self, views, y, splits, *, role_ablations):
        x, pairs = (np.stack(a) for a in zip(*views, strict=True))
        self.models = []
        self.meta = {}
        all_raw, all_active = [], []
        for i in range(len(ROLES)):
            data, active = _inputs(x, pairs, [i])
            model, oof = _crossfit(data, y, active, splits)
            self.models.append(model)
            all_raw.append(oof)
            all_active.append(active)
        logits, masks = np.array(all_raw).T, np.array(all_active).T
        self.oof = np.where(masks, expit(logits), 0.5)
        for drop in ([None, *range(3)] if role_ablations else [None]):
            ids = [i for i in range(3) if i != drop]
            self.meta[drop] = _learn(_stack_data(logits, masks, pairs, ids), y, masks[:, ids].any(axis=1))

    def predict(self, features, pairs):
        x, p = features[None], pairs[None]
        raw, masks, inputs = [], [], []
        for i, model in enumerate(self.models):
            data, active = _inputs(x, p, [i])
            raw.append(float(model.raw(data[0])) if active[0] else 0.)
            masks.append(bool(active[0]))
            inputs.append(data[0])
        predictions = {}
        for drop, meta in self.meta.items():
            ids = [i for i in range(3) if i != drop]
            active = any(masks[i] for i in ids)
            vector = [raw[i] for i in ids] + [masks[i] for i in ids] + [pairs[i] for i in ids]
            predictions[drop] = float(expit(meta.raw(vector))) if active else None
        # Algebraic negative control. Expand the affine stack into one masked
        # feature expression; this path never consumes role logits or role scores.
        meta = self.meta[None]
        flat = meta.intercept + meta.coef[6:] @ pairs
        for i, base in enumerate(self.models):
            if masks[i]:
                flat += meta.coef[3+i] + meta.coef[i] * base.intercept
                flat += (meta.coef[i] * base.coef) @ inputs[i]
        roles = [float(expit(raw[i])) if masks[i] else None for i in range(3)]
        return predictions, roles, (float(expit(flat)) if any(masks) else None)


class Collective:
    def __init__(self, evidence, labels, groups, splits):
        self.families = tuple(sorted({r.family for e in evidence for r in e.rows}))
        if not 1 <= len(self.families) <= MAX_FAMILIES:
            raise ValueError("development family budget")
        self.stacks = {}
        for drop in (None, *self.families):
            families = [f for f in self.families if f != drop]
            if families:
                views = [e.view(families) for e in evidence]
                self.stacks[drop] = _Stack(views, labels, splits, role_ablations=drop is None)
        # Select a singleton using only group-held-out development predictions.
        singleton = {f"role:{r}": self.stacks[None].oof[:, i] for i, r in enumerate(ROLES)}
        self.direct = {}
        for name in ("pooled_single", *(f"family:{f}" for f in self.families)):
            families = self.families if name == "pooled_single" else [name.removeprefix("family:")]
            views = [e.view(families) for e in evidence]
            x, p = (np.stack(a) for a in zip(*views, strict=True))
            data, active = _inputs(x, p, [0, 1, 2])
            self.direct[name], oof = _crossfit(data, labels, active, splits)
            if name != "pooled_single":
                singleton[name] = np.where(active, expit(oof), 0.5)
        # Evaluate each group equally. Abstention has the neutral 0.5 score for selection only.
        def group_loss(name):
            loss = (singleton[name] - labels) ** 2
            return np.mean([loss[groups == g].mean() for g in np.unique(groups)])
        self.best_individual = min(singleton, key=lambda k: (group_loss(k), k))

    def score(self, window):
        e = _Evidence(window)
        full, pairs = e.view(self.families)
        preds, roles, matched = self.stacks[None].predict(full, pairs)
        scores = dict(zip((f"role:{r}" for r in ROLES), roles, strict=True))
        scores.update({f"without_role:{r}": preds[i] for i, r in enumerate(ROLES)})
        measured = [v for v in roles if v is not None]
        scores.update(collective=preds[None], matched_single=matched,
                      mean=float(np.mean(measured)) if measured else None)
        for family in self.families:
            others = [f for f in self.families if f != family]
            scores[f"without_family:{family}"] = (
                self.stacks[family].predict(*e.view(others))[0][None] if others else None
            )
        for name, model in self.direct.items():
            a, b = (full, pairs) if name == "pooled_single" else e.view([name.removeprefix("family:")])
            data, active = _inputs(a[None], b[None], [0, 1, 2])
            scores[name] = float(expit(model.raw(data[0]))) if active[0] else None
        families = [scores[f"family:{f}"] for f in self.families]
        scores["max_family"] = max((x for x in families if x is not None), default=None)
        scores["best_individual"] = scores[self.best_individual]
        return scores

    def explain(self, window):
        e = _Evidence(window)
        features, pairs = e.view(self.families)
        pos, neg = features[:, 0, :2].max(axis=0)
        return {
            "as_of": window.as_of,
            "observations": [{**asdict(r), "signed_standardized": _standardized(r)} for r in e.rows],
            "unknown_families": sorted(set(e.counts) - set(self.families)),
            "lineage_count": len({d for f in self.families for d in e.by_family.get(f, {})}),
            "independent_pair_strength": float(pairs[0]),
            "role_evidence": {
                role: {f: {"above": float(row[i, 0]), "below": float(row[i, 1]),
                           "available": bool(row[i, 2]), "recency": float(row[i, 3]),
                           "missing_fraction": float(row[i, 4]), "source_reported": bool(row[i, 5]),
                           "dependencies": sorted(d for d, packet in e.by_family.get(f, {}).items()
                                                  if packet[i, 2])}
                       for f, row in zip(self.families, features, strict=True)}
                for i, role in enumerate(ROLES)
            },
            "competing_explanations": {
                "above_reference": float(pos), "below_reference": float(neg),
                "isolated_excursion": float(max(0., features[:, 0, :2].max() - features[:, 1, :2].max())),
                "sustained_departure": float(features[:, 1, :2].max()),
                "shared_source_or_common_cause": float(max(0., max(pos, neg) - pairs[0])),
            },
            "missing_refs": [r.ref for r in e.rows if r.value is None or r.quality == 0],
            "effect_authorized": False,
        }


def fit(windows, labels, groups):
    """Fit on independent development groups only. The scorer owns the evaluation split."""
    if not 4 <= len(windows) <= 4096 or not len(windows) == len(labels) == len(groups):
        raise ValueError("development group and window counts must agree and fit the budget")
    if sum(len(w.observations) for w in windows) > 1_000_000:
        raise ValueError("development observation budget exceeded")
    y, g = np.asarray(labels), np.asarray(groups)
    if y.ndim != 1 or g.ndim != 1 or set(np.unique(y)) != {0, 1}:
        raise ValueError("expected binary development labels and one group per window")
    n_groups = len(np.unique(g))
    if n_groups < 4:
        raise ValueError("at least four independent development groups required")
    folds = list(GroupKFold(n_splits=min(5, n_groups)).split(y, y, g))
    if any(len(np.unique(y[train])) != 2 for train, _ in folds):
        raise ValueError("each group-training fold needs both classes")
    return Collective([_Evidence(w) for w in windows], y, g, folds)


def native_comparisons(events, until, *, tenant="genesis4"):
    """Execute the production read-only analytical entry point on typed, synthetic events."""
    from backend.agentic_defense import AgenticDefenseControlPlane

    result = {}
    for name, extended in (("core12", False), ("extended19", True)):
        report = AgenticDefenseControlPlane().investigate(
            tenant=tenant, events=events, until=until, include_extended_agents=extended,
        )
        triage = report["triage"].get("category_counts", {})
        status = {role: row["status"] for role, row in report["execution_accounting"]["per_agent"].items()}
        result[name] = {
            "roles": report["investigation_profile"]["selected_roles"],
            "role_status": status,
            "invoked": report["agents_invoked"], "triage": triage,
            "operational_referral": (
                bool(triage.get("operational_failure", 0)) if status["alert_triage"] == "completed" else None
            ),
            "verification_verdict": report["independent_verification"].get("verdict"),
            "effect_authorized": report["effect_authorized"],
        }
        if extended:
            result["evidence_graph"] = report["collective_review"]
    return result
