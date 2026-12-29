"""Opt-in local alert lifecycle with fixed-cadence, receipt-time and retry contracts.

Only reports a decision. Never pages, mutates an incident store or authorizes
responses. An open episode during missingness is unresolved, not verified active.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from numbers import Real
import re

_LIMIT = 2**63 - 1
_STATES = {"UNKNOWN", "OPEN", "RECOVERY_PENDING", "RELEASED", "BELOW_ENTRY"}
_FIELDS = {"schema", "policy", "last_end", "last_received", "last_issue", "last_score",
           "last_state", "ordinal", "open_ordinal", "quiet_streak"}


def _number(x, *, nullable=False):
    if x is None and nullable:
        return None
    if not isinstance(x, Real) or isinstance(x, bool):
        raise ValueError("expected a finite nonnegative score")
    try:
        y = float(x)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("expected a finite nonnegative score") from exc
    if not isfinite(y) or y < 0:
        raise ValueError("expected a finite nonnegative score")
    return y


def _clock(x):
    if type(x) is not int or not 0 <= x <= _LIMIT:
        raise ValueError("expected bounded integer UTC microseconds")
    return x


@dataclass(frozen=True, slots=True)
class EpisodePolicy:
    stream_epoch: str
    cadence_us: int
    threshold: float
    lo_ratio: float = .5
    release_k: int = 6

    def __post_init__(self):
        if not isinstance(self.stream_epoch, str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",self.stream_epoch) is None:
            raise ValueError("expected bound pseudonymous stream epoch")
        if type(self.cadence_us) is not int or not 1 <= self.cadence_us <= 10**12:
            raise ValueError("expected explicit bounded source cadence")
        if type(self.release_k) is not int or not 1 <= self.release_k <= 4096:
            raise ValueError("invalid confirmed recovery length")
        threshold, ratio = _number(self.threshold), _number(self.lo_ratio)
        if ratio > 1:
            raise ValueError("invalid low threshold ratio")
        object.__setattr__(self,"threshold",threshold)
        object.__setattr__(self,"lo_ratio",ratio)

    def high(self, score):
        return score >= self.threshold and score > 0.

    def low(self, score):
        lo = self.threshold*self.lo_ratio
        return score < lo or lo == 0. and score == 0.


@dataclass(frozen=True, slots=True)
class EpisodeDecision:
    stream_epoch: str
    sample_end_us: int
    issued_at_us: int
    state: str
    accepted: bool
    available: bool
    open_ordinal: int | None
    opened_ordinal: int | None
    closed_ordinal: int | None
    missing_slots: int


class ReceiptEpisodeGate:
    """Bounded state for one independently verified stream/cadence.

    Caller must atomically save checkpoint and downstream decision if restart
    safety is required. A checkpoint does not detect rollback or establish
    observation provenance. Only the immediately last slot supports idempotent
    retry; older/out-of-order rows are rejected, not replayed.
    """

    def __init__(self, policy: EpisodePolicy):
        if type(policy) is not EpisodePolicy:
            raise ValueError("expected explicit episode policy")
        self.policy = policy
        self._last_end = self._last_received = self._last_issue = self._last_score = None
        self._last_state = None
        self._ordinal = self._quiet = 0
        self._open = None

    def _decision(self, end, issue, status, available, accepted, opened=None, closed=None, missing=0):
        return EpisodeDecision(self.policy.stream_epoch,end,issue,status,accepted,available,
                               self._open,opened,closed,missing)

    def observe(self, sample_end_us: int, received_at_us: int, issued_at_us: int,
                score: float | None) -> EpisodeDecision:
        """Consume one known slot or explicit unavailable marker.

        Missing marker receipt is the time that unavailability was known.
        A valid retry preserves original sample and receipt identity; a later
        retry issue clock advances only the chronology watermark, not episode
        evidence. No score-based update ever reads future observations.
        """
        end, received, issue = map(_clock,(sample_end_us,received_at_us,issued_at_us))
        s = _number(score,nullable=True)
        if not end <= received <= issue or self._last_issue is not None and issue < self._last_issue:
            raise ValueError("invalid availability or issue chronology")
        missing = 0
        if self._last_end is not None:
            delta = end-self._last_end
            if delta == 0:
                if received != self._last_received or s != self._last_score:
                    raise ValueError("conflicting source slot retry")
                self._last_issue = issue
                return self._decision(end,issue,self._last_state,s is not None,False)
            if delta < 0 or delta % self.policy.cadence_us or received < self._last_received:
                raise ValueError("disordered receipt or misaligned source slot")
            missing = delta//self.policy.cadence_us-1
        quiet = 0 if missing else self._quiet
        ordinal, ongoing = self._ordinal,self._open
        opened = closed = None
        if s is None:
            quiet = 0
            status = "UNKNOWN"
        elif ongoing is not None:
            if self.policy.low(s):
                quiet += 1
                if quiet >= self.policy.release_k:
                    closed,ongoing,quiet = ongoing,None,0
                    status = "RELEASED"
                else:
                    status = "RECOVERY_PENDING"
            else:
                quiet = 0
                status = "OPEN"
        elif self.policy.high(s):
            if ordinal >= _LIMIT:
                raise ValueError("episode ordinal exhausted")
            ordinal += 1
            opened = ongoing = ordinal
            status = "OPEN"
        else:
            status = "BELOW_ENTRY"
        self._last_end,self._last_received,self._last_issue,self._last_score = end,received,issue,s
        self._last_state,self._ordinal,self._open,self._quiet = status,ordinal,ongoing,quiet
        return self._decision(end,issue,status,s is not None,True,opened,closed,missing)

    def checkpoint(self) -> dict:
        """JSON-compatible state for trusted caller-managed durable storage."""
        return {"schema":1,"policy":asdict(self.policy),"last_end":self._last_end,
                "last_received":self._last_received,"last_issue":self._last_issue,
                "last_score":self._last_score,"last_state":self._last_state,
                "ordinal":self._ordinal,"open_ordinal":self._open,"quiet_streak":self._quiet}

    @classmethod
    def resume(cls, policy: EpisodePolicy, checkpoint: dict):
        """Validate shape and state invariants. Authenticity/rollback external."""
        gate = cls(policy)
        if type(checkpoint) is not dict or set(checkpoint)!=_FIELDS or type(checkpoint["schema"]) is not int or checkpoint["schema"]!=1:
            raise ValueError("unsupported episode checkpoint")
        raw_policy = checkpoint["policy"]
        if type(raw_policy) is not dict or set(raw_policy)!=set(asdict(policy)):
            raise ValueError("incomplete checkpoint stream policy")
        try:
            recovered_policy = EpisodePolicy(**raw_policy)
        except (TypeError,ValueError) as exc:
            raise ValueError("invalid checkpoint stream policy") from exc
        if recovered_policy != policy:
            raise ValueError("checkpoint belongs to a different stream or policy")
        end,received,issue=(checkpoint[k] for k in ("last_end","last_received","last_issue"))
        s=_number(checkpoint["last_score"],nullable=True)
        status=checkpoint["last_state"]
        ordinal,ongoing,quiet=(checkpoint[k] for k in ("ordinal","open_ordinal","quiet_streak"))
        if (type(ordinal) is not int or not 0<=ordinal<=_LIMIT or type(quiet) is not int
                or not 0<=quiet<policy.release_k
                or ongoing is not None and (type(ongoing) is not int or ongoing!=ordinal or ordinal==0)
                or ongoing is None and quiet):
            raise ValueError("inconsistent checkpoint episode state")
        if end is None:
            if any(x is not None for x in (received,issue,s,status,ongoing)) or ordinal or quiet:
                raise ValueError("inconsistent empty episode checkpoint")
            return gate
        end,received,issue=map(_clock,(end,received,issue))
        if not end<=received<=issue or not isinstance(status,str) or status not in _STATES:
            raise ValueError("invalid checkpoint clock or status")
        if s is None:
            okay=status=="UNKNOWN" and quiet==0
        elif ongoing is not None:
            okay=(status=="RECOVERY_PENDING" and quiet>0 and policy.low(s)
                  or status=="OPEN" and quiet==0 and not policy.low(s))
        else:
            okay=(status=="BELOW_ENTRY" and not policy.high(s)
                  or status=="RELEASED" and ordinal>0 and policy.low(s))
        if not okay:
            raise ValueError("checkpoint state conflicts with latest evidence")
        gate._last_end,gate._last_received,gate._last_issue,gate._last_score=end,received,issue,s
        gate._last_state,gate._ordinal,gate._open,gate._quiet=status,ordinal,ongoing,quiet
        return gate
