"""Finite immutable analytical limits and thread-safe per-investigation accounting."""

from __future__ import annotations

import time
from dataclasses import dataclass
from threading import Event, Lock

from backend.agentic_contracts import MAX_DELEGATION_DEPTH


class AgentBudgetExceeded(RuntimeError):
    """Investigation exceeded an enforced local resource limit."""


class AgentCapacityExceeded(AgentBudgetExceeded):
    """Shared analytical resources are temporarily saturated, unrelated to request validity."""


class AgentSuspendedError(RuntimeError):
    """Investigation cancelled or suspended by the operator."""


@dataclass(frozen=True, slots=True)
class ExecutionLimits:
    max_steps: int
    max_delegation_depth: int
    max_events: int
    deadline_seconds: float
    max_concurrency: int

    def __post_init__(self) -> None:
        for value, low, high in (
            (self.max_steps, 0, 64),
            (self.max_events, 0, 10_000),
            (self.max_delegation_depth, 1, MAX_DELEGATION_DEPTH),
            (self.max_concurrency, 1, 19),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("invalid bounded investigation limits")
        if (
            type(self.deadline_seconds) not in (int, float)
            or not 0 < self.deadline_seconds <= 300
        ):
            raise ValueError("invalid bounded investigation deadline")


class ExecutionBudget:
    """Running counters are private; a stopped run cannot be restarted or granted extra steps."""

    __slots__ = ("_cancel", "_limits", "_lock", "_started", "_used")

    def __init__(
        self,
        max_steps: int = 48,
        max_delegation_depth: int = 4,
        max_events: int = 2000,
        deadline_seconds: float = 15.0,
        max_concurrency: int = 4,
        *,
        cancelled: bool = False,
    ):
        self._limits = ExecutionLimits(
            max_steps,
            max_delegation_depth,
            max_events,
            deadline_seconds,
            max_concurrency,
        )
        self._started = time.monotonic()
        self._used = 0
        self._cancel = Event()
        self._lock = Lock()
        self.cancelled = cancelled

    @property
    def limits(self) -> ExecutionLimits:
        return self._limits

    @property
    def max_events(self) -> int:
        return self._limits.max_events

    @property
    def max_delegation_depth(self) -> int:
        return self._limits.max_delegation_depth

    @property
    def max_steps(self) -> int:
        return self._limits.max_steps

    @property
    def max_concurrency(self) -> int:
        return self._limits.max_concurrency

    @property
    def deadline_seconds(self) -> float:
        return self._limits.deadline_seconds

    @property
    def steps_used(self) -> int:
        with self._lock:
            return self._used

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @cancelled.setter
    def cancelled(self, stopped: bool) -> None:
        if type(stopped) is not bool or (self.cancelled and not stopped):
            raise ValueError("cancellation must be boolean and cannot be revoked")
        if stopped:
            self._cancel.set()

    def remaining_seconds(self) -> float:
        return max(
            0.0, self._limits.deadline_seconds - (time.monotonic() - self._started)
        )

    def check_active(self) -> None:
        if self.cancelled:
            raise AgentSuspendedError("ASI08: investigation cancelled")
        if self.remaining_seconds() <= 0:
            raise AgentBudgetExceeded(
                "ASI08: investigation wall-clock deadline exceeded"
            )

    def consume_step(self) -> None:
        with self._lock:
            self.check_active()
            if self._used >= self._limits.max_steps:
                raise AgentBudgetExceeded("ASI08: investigation step budget exceeded")
            self._used += 1
