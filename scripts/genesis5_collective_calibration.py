"""Offline calibration of one frozen whole-capture ranking statistic across groups.

This is a retrospective normal-reference rank, not a probability of incident or
authority to act. Correct false-referral interpretation requires independently
admitted exchangeable captures. Metadata checks cannot establish exchangeability.
"""
from dataclasses import dataclass
from fractions import Fraction
from math import isfinite


@dataclass(frozen=True, slots=True)
class Design:
    model_sha256: str
    source_profile: str
    window_design: str
    availability_profile: str


@dataclass(frozen=True, slots=True)
class Capture:
    capture_id: str
    dependence_group: str
    # Integers on one verified clock. Target admission cannot know its future.
    start: int
    end: int
    score: float | None
    design: Design


@dataclass(frozen=True, slots=True)
class ConfirmedNormal:
    capture: Capture
    adjudicated_at: int


LIMIT = 4096


def _valid_capture(c):
    if not isinstance(c, Capture) or not isinstance(c.design, Design):
        raise ValueError("typed capture and design required")
    if any(type(s) is not str or not 1 <= len(s) <= 256 for s in (
        c.capture_id, c.dependence_group, c.design.source_profile,
        c.design.window_design, c.design.availability_profile,
    )):
        raise ValueError("invalid provenance key")
    pin = c.design.model_sha256
    if (type(pin) is not str or len(pin) != 64
            or any(char not in "0123456789abcdef" for char in pin)):
        raise ValueError("model pin must be a lowercase SHA-256")
    if not (type(c.start) is int and type(c.end) is int and c.start < c.end):
        raise ValueError("invalid capture time bounds")
    if c.score is not None and (type(c.score) not in (float, int)
                               or not isfinite(c.score) or not 0 <= c.score <= 1):
        raise ValueError("invalid frozen rank score")


def qualify(query, archive, *, review_id=None, alpha=Fraction(1, 20)):
    """Only use externally admitted comparable normal units; refuse ambiguous custody.

    A review ID records who owns group/coverage assumptions; it doesn't prove
    those assumptions. Each normal slot must already be confirmed before the
    query begins. Incomplete comparable rosters are not silently selected away.
    """
    _valid_capture(query)
    if type(archive) not in (list, tuple) or len(archive) > LIMIT:
        raise ValueError("bounded calibration roster required")
    if not isinstance(alpha, Fraction) or not 0 < alpha < 1:
        raise ValueError("explicit rational significance level required")
    need = (alpha.denominator + alpha.numerator - 1)//alpha.numerator - 1
    n = len(archive)

    def reply(status, rank=None, denominator=None, decision=None):
        return {"status": status, "observed_units": n, "minimum_units": need,
                "numerator": rank, "denominator": denominator, "referral": decision,
                "effect_authorized": False, "promotion_eligible": False}

    if not isinstance(review_id, str) or not 1 <= len(review_id) <= 256:
        return reply("unverified_group_admission")
    captures, groups = {query.capture_id}, {query.dependence_group}
    eligible = True
    known = []
    for row in archive:
        if not isinstance(row, ConfirmedNormal):
            raise ValueError("prior normal adjudication required")
        c = row.capture
        _valid_capture(c)
        if type(row.adjudicated_at) is not int or row.adjudicated_at < c.end:
            raise ValueError("normal adjudication predates completed capture")
        if c.capture_id in captures or c.dependence_group in groups:
            raise ValueError("shared capture or dependence group")
        captures.add(c.capture_id)
        groups.add(c.dependence_group)
        if (row.adjudicated_at > query.start or c.design != query.design
                or c.end-c.start != query.end-query.start):
            eligible = False
        known.append(c.score)
    if not eligible:
        return reply("incomparable_or_unavailable_reference")
    if n < need:
        return reply("insufficient_independent_units")
    if query.score is None:
        return reply("missing_target_score")
    # Missing comparable calibration ranks are treated as maximal: unknown cannot
    # strengthen a referral. Ties also count against the proposed referral.
    k = 1 + sum(x is None or x >= query.score for x in known)
    den = n + 1
    return reply("normal_reference_rank_only", k, den,
                 k*alpha.denominator <= den*alpha.numerator)
