"""Unit-aware evidence departures and group-OOF conditional reliability.

Native scalar levels are not rates. Counter rates require verified temporality,
stable series identity and monotonicity. Unknown publisher observation units
remain opaque; no guessed physical conversion or failure annotation.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from backend.evaluation.dependence_fusion import FusionModel, fit_oof
from backend.evaluation.typed_operational_cards import EvidenceCard, _quantile


@dataclass(frozen=True, slots=True)
class CounterSemantics:
    unit: str | None
    instrument_identity: str | None
    cumulative: bool | None
    monotonic: bool | None


def verified_counter_rates(samples: Sequence[tuple[int, int, float]], semantics: CounterSemantics):
    """Per-second rate from verified cumulative series with explicit epoch start.

    Each tuple is (time_ns, start_time_ns, observed_counter). A start-time
    change is a discontinuity, even if the new counter exceeds the old one.
    Never infer an epoch/reset from the value or a metric suffix alone.
    """
    if not (semantics.unit and semantics.instrument_identity and semantics.cumulative is True and semantics.monotonic is True):
        return ()
    if any(type(t) is not int or type(start) is not int or not 0<=start<=t
           or type(v) not in (int,float) or not 0<=v<=1e100 for t,start,v in samples):
        raise ValueError("invalid counter sample")
    rates=[]
    for (t1,start1,v1),(t2,start2,v2) in pairwise(samples):
        dt=t2-t1
        if dt<=0 or start2<start1:
            raise ValueError("ambiguous counter timing")
        if start2!=start1:
            continue
        if v2<v1:
            raise ValueError("counter reversal inside one epoch")
        rates.append((t2,float((v2-v1)/(dt/1e9)),semantics.unit+"/s"))
    return tuple(rates)


def _key(c: EvidenceCard) -> tuple[str,str,str,str]:
    return c.producer,c.service,c.descriptor,c.unit


def _bounded(delta: float, scale: float) -> float | None:
    if scale<=0:
        # Zero native baseline with no known resolving amplitude cannot
        # distinguish a rounding crumb from a meaningful excursion.
        return None
    return delta/(delta+scale)


def semantic_scores(query: Sequence[EvidenceCard], normal: Sequence[Sequence[EvidenceCard]]) -> tuple[dict[str,float],dict[str,int]]:
    """Compute same-unit, reference-only departure scale and signed status deviations.

    Native units never cross descriptor boundaries. This is a heuristic robust
    noise floor, not metrological resolution or probability confidence.
    """
    keys=defaultdict(list)
    pool=defaultdict(list)
    for window in normal:
        unique={}
        for c in window:
            k=_key(c)
            if k in unique and unique[k]!=c:
                raise ValueError("ambiguous reference card")
            unique[k]=c
        for k,c in unique.items():
            keys[k].append(c)
            pool[(c.producer,c.descriptor,c.unit)].append(c)
    per=defaultdict(list)
    pooled_typical: dict[tuple[str,str,str,str], float] = {}
    by_counts=dict.fromkeys(("supported_cards","unmatched_cards","unknown_native_scale","binary_rate_cards","native_level_cards"),0)
    unique_query = {}
    for c in query:
        k = _key(c)
        if k in unique_query and unique_query[k] != c:
            raise ValueError("ambiguous query card")
        unique_query[k] = c
    for c in unique_query.values():
        prior=keys[_key(c)]
        if len(prior)<2:
            by_counts["unmatched_cards"]+=1
            continue
        if c.unit.startswith("binary_"):
            # An observed error/ warning share is a count fraction, not a
            # cumulative counter; a fall cannot by itself be adverse evidence.
            expected=median(x.mean for x in prior)
            # A one-record resolving step and reference dispersion are
            # heuristic floors. Nested spans/logs can be correlated.
            scale=max(1/min(c.count,*(x.count for x in prior)),median(abs(x.mean-expected) for x in prior),.05*expected)
            score=_bounded(max(0.,c.mean-expected),scale)
            by_counts["binary_rate_cards"]+=1
        else:
            candidates=[]
            neighbors=pool[c.producer,c.descriptor,c.unit]
            for stat in ("median","q95"):
                centers=[getattr(x,stat) for x in prior]
                center=median(centers)
                # Estimate scale solely from already observed reference
                # windows: local dispersion, within-card upper spread,
                # and an attenuated same-unit typical magnitude across services.
                population_key = c.producer,c.descriptor,c.unit,stat
                if population_key not in pooled_typical:
                    pooled_typical[population_key] = median(abs(getattr(x,stat)) for x in neighbors)
                typical=pooled_typical[population_key]
                scale=max(1.4826*median(abs(x-center) for x in centers),
                          median(abs(x.q95-x.median) for x in prior),
                          .05*abs(center), .01*typical)
                sc=_bounded(abs(getattr(c,stat)-center),scale)
                if sc is not None:
                    candidates.append(sc)
            score=max(candidates) if candidates else None
            by_counts["native_level_cards"]+=1
        if score is None:
            by_counts["unknown_native_scale"]+=1
            continue
        by_counts["supported_cards"]+=1
        per[c.producer].append(score)
    return {f:_quantile(v,.90) for f,v in sorted(per.items())},by_counts


@dataclass(frozen=True,slots=True)
class ConditionalFusion:
    base: FusionModel
    system_weights: Mapping[str,tuple[float,...]]

    def predict(self, system: str, row: Mapping[str,float]):
        out=self.base.predict(row)
        keys=[i for i,k in enumerate(self.base.features) if k in row]
        weights=self.system_weights.get(system,self.base.weights)
        supported=sum(weights[i] for i in keys)
        out["conditional"]=(sum(weights[i]*row[self.base.features[i]] for i in keys)/supported if supported else None)
        return out


def fit_conditional(pairs: Sequence[tuple[str,str,Mapping[str,float],Mapping[str,float]]]) -> ConditionalFusion:
    """Use OOF rank errors and conditional reliability shrunk by eight pooled pseudo-groups."""
    base=fit_oof([(group,norm,incident) for group,_,norm,incident in pairs])
    per_system=defaultdict(list)
    for group,sys,norm,incident in pairs:
        per_system[sys].append((group,norm,incident))
    system_weights={}
    for sys,grouped in sorted(per_system.items()):
        vals=[]
        for j,f in enumerate(base.features):
            local=[1.0 if inc[f]>norm[f] else .5 if inc[f]==norm[f] else 0.0
                   for _,norm,inc in grouped if f in norm and f in inc]
            overall=[1.0 if inc[f]>norm[f] else .5 if inc[f]==norm[f] else 0.0
                     for _,_,norm,inc in pairs if f in norm and f in inc]
            pooled=(1+sum(overall))/(2+len(overall))
            shrink=(8*pooled+sum(local))/(8+len(local))
            # Only condition the OOF evidence reliability. Preserve global
            # dependence penalty and do not use system-specific cutoffs.
            vals.append(base.weights[j]*shrink/pooled)
        system_weights[sys]=tuple(vals)
    return ConditionalFusion(base,system_weights)
