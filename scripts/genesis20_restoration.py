"""Pure analysis of supplied controlled paired observations. Not a runtime causal certificate."""
from dataclasses import dataclass


@dataclass(frozen=True)
class PairedReading:
    # These keys bind observations received from a trusted experiment owner;
    # they neither attest a proper restoration nor authenticate the producer.
    site: str
    block: str
    pair_id: str
    before: int
    after: int
    sham_before: int
    sham_after: int


@dataclass(frozen=True)
class LocalEffects:
    status: str
    forced: tuple[str, ...] = ()
    possible: tuple[str, ...] = ()
    ruled_out: tuple[str, ...] = ()


def assess_local_effects(sites, blocks, readings, *, paired_error, effect_floor, matched_design_attested):
    """Estimate support of *local additive shifts* under a caller-established design.

    In an acyclic system, keep exogenous draws, shared causes and other mechanisms
    fixed. Apply exactly one local additive-restoration intervention. Its own-site
    noiseless difference is the removed local shift (parents are unchanged). Latent
    and propagated shifts may coexist even when every local shift is known.
    paired_error bounds the error of the DIFFERENCE, not each single measurement.
    Each site has one constant local effect across blocks, zero or |effect|>=floor.
    If this separation or exclusion restriction lacks independent grounding, do
    not call the result supported. No attempt is made to authenticate raw logs.
    """
    if type(matched_design_attested) is not bool:
        raise ValueError("require explicit assumption review")
    if not matched_design_attested:
        return LocalEffects("unverified_pairing_or_design")
    if any(type(x) is not int or not 0 <= x <= 10**9 for x in (paired_error, effect_floor)) or effect_floor < 1:
        raise ValueError("positive detectable-effect floor and nonnegative paired error required")
    def names(items, lo, hi):
        return (type(items) is tuple and lo <= len(items) <= hi
                and all(type(x) is str and 0 < len(x) <= 128 and x.strip() for x in items)
                and len(set(items)) == len(items))
    if not names(sites, 1, 32) or not names(blocks, 2, 256):
        raise ValueError("unique enrolled sites and at least two distinct blocks required")
    if type(readings) is not tuple or len(readings) > len(sites)*len(blocks):
        raise ValueError("invalid paired panel size")
    expected={(s,b) for s in sites for b in blocks}
    seen=set()
    ids=set()
    intervals={}
    for row in readings:
        if (type(row) is not PairedReading or (row.site,row.block) not in expected
                or (row.site,row.block) in seen or type(row.pair_id) is not str
                or not row.pair_id.strip() or len(row.pair_id)>128 or row.pair_id in ids
                or any(type(x) is not int or abs(x)>10**12 for x in (row.before,row.after,row.sham_before,row.sham_after))):
            raise ValueError("invalid or duplicate paired record")
        seen.add((row.site,row.block))
        ids.add(row.pair_id)
        if abs(row.sham_before-row.sham_after) > paired_error:
            return LocalEffects("failed_negative_control")
        delta=row.before-row.after
        lo,hi=delta-paired_error,delta+paired_error
        if row.site in intervals:
            a,b=intervals[row.site]
            lo,hi=max(lo,a),min(hi,b)
        if lo>hi:
            return LocalEffects("inconsistent_paired_observations")
        intervals[row.site]=lo,hi
    if seen != expected:
        return LocalEffects("incomplete_paired_panel")
    forced=[]; possible=[]; absent=[]
    for s in sites:
        lo,hi=intervals[s]
        admits_zero=lo<=0<=hi
        admits_effect=lo<=-effect_floor or hi>=effect_floor
        if not (admits_zero or admits_effect):
            return LocalEffects("inconsistent_effect_contract")
        if admits_effect:
            possible.append(s)
            if not admits_zero:
                forced.append(s)
        else:
            absent.append(s)
    return LocalEffects("conditional_local_support" if forced==possible else "partially_identified",
                        tuple(forced),tuple(possible),tuple(absent))
