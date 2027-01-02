"""Bound parallel work across investigations, not only within an individual request."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, CancelledError, Future, ThreadPoolExecutor, wait
from contextvars import Context
from threading import BoundedSemaphore, Event
from typing import TypeVar

T = TypeVar("T")


class StageCapacityError(RuntimeError):
    """A caller must retry later; no work is placed in an unbounded queue."""


class BoundedStageScheduler:
    """The queue + running worker cap is process-wide in the default singleton.

    A running Python function cannot be terminated safely. On a stop, return
    without joining, prevent publication through the caller's stop gate, and
    retain each outstanding permit until its queue item is drained and its
    worker wrapper actually exits, including work stopped before dispatch.
    """

    def __init__(self, workers: int, capacity: int):
        if (
            type(workers) is not int
            or type(capacity) is not int
            or not 1 <= workers <= capacity <= 64
        ):
            raise ValueError("invalid shared stage worker capacity")
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="opsblaze-agent"
        )
        self._capacity = BoundedSemaphore(capacity)

    def _submit(self, work: Callable[[], T], stopped: Event) -> Future[T]:
        if not self._capacity.acquire(blocking=False):
            raise StageCapacityError("analytical worker capacity exhausted")

        # A completed future can wake waiters before its done callbacks run.
        # Return a running permit before publishing the result, not afterwards.
        def run_and_release() -> T:
            try:
                # A queued item stopped by its caller must occupy its permit
                # until the executor drains the item, but never invoke work.
                if stopped.is_set():
                    raise CancelledError("analytical stage stopped before dispatch")
                # Context does not cross tenant or investigation boundaries.
                return Context().run(work)
            finally:
                self._capacity.release()

        try:
            fut = self._pool.submit(run_and_release)
        except BaseException:
            self._capacity.release()
            raise

        # Executor shutdown(cancel_futures=True) drains cancelled items itself.
        # Request cancellation must not use Future.cancel(): the thread pool
        # would retain the skipped queue items while permits were returned.
        def release_if_not_started(done: Future[T]) -> None:
            if done.cancelled():
                self._capacity.release()

        fut.add_done_callback(release_if_not_started)
        return fut

    def run(
        self,
        work: Mapping[str, Callable[[], T]],
        *,
        parallelism: int,
        check_active: Callable[[], None],
        remaining: Callable[[], float],
        stopped: Event,
    ) -> dict[str, T]:
        if type(parallelism) is not int or not 1 <= parallelism <= 19:
            raise ValueError("invalid investigation parallelism")
        pending = iter(sorted(work))
        futures: dict[Future[T], str] = {}
        results: dict[str, T] = {}
        try:
            while len(results) < len(work):
                check_active()
                while len(futures) < parallelism:
                    name = next(pending, None)
                    if name is None:
                        break
                    check_active()
                    futures[self._submit(work[name], stopped)] = name
                completed, _ = wait(
                    tuple(futures),
                    timeout=min(0.05, remaining()),
                    return_when=FIRST_COMPLETED,
                )
                check_active()
                for future in sorted(completed, key=futures.__getitem__):
                    name = futures.pop(future)
                    results[name] = future.result()
        except BaseException:
            stopped.set()
            # Do not return permits early merely because the request stopped.
            # The executor retains cancelled futures' queue entries until a
            # worker becomes free. Dispatch skips stopped work and releases
            # their permits as each entry is actually drained.
            raise
        return {name: results[name] for name in sorted(results)}

    def shutdown(self) -> None:
        """Used at explicit process/test teardown, never as a request deadline."""
        self._pool.shutdown(wait=True, cancel_futures=True)


SHARED_ANALYTICAL_STAGE = BoundedStageScheduler(workers=16, capacity=32)
