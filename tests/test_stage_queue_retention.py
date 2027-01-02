"""Bounded local threadpool cancellation/resource lifetime controls."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Event
import gc
import time
import weakref

import pytest

from backend.agent_stage_scheduler import BoundedStageScheduler, StageCapacityError


class CallerStopped(Exception):
    pass


class LocalPayload:
    pass


def run_ordinary(pool, work, *, stopped=None):
    return pool.run(work, parallelism=1, check_active=lambda:None,
                    remaining=lambda:1.0, stopped=stopped or Event())


def cancel_queued(pool, work):
    # Cancellation occurs after admission, when the caller next polls.
    waited = Event()

    def remaining():
        waited.set()
        return 0.0

    def check_active():
        if waited.is_set():
            raise CallerStopped

    return pool.run({"queued":work},parallelism=1, check_active=check_active,
                    remaining=remaining, stopped=Event())


def test_cancelled_queue_items_count_against_capacity_until_executor_drains():
    pool = BoundedStageScheduler(workers=1,capacity=2)
    entered, release = Event(), Event()
    refs = []
    invocations = []

    def blocked():
        entered.set()
        assert release.wait(5)
        return "done"

    try:
        with ThreadPoolExecutor(max_workers=1) as leader:
            first=leader.submit(run_ordinary,pool,{"occupied":blocked})
            try:
                assert entered.wait(5)
                for i in range(8):
                    payload=LocalPayload()
                    refs.append(weakref.ref(payload))

                    def queued(value=payload):
                        invocations.append(value)
                        return "unexpected"

                    expected=CallerStopped if i==0 else StageCapacityError
                    # No extra item can be admitted while the stopped item still
                    # retains its queue slot and the running worker is occupied.
                    with pytest.raises(expected):
                        cancel_queued(pool,queued)
                    del payload,queued
                gc.collect()
                assert sum(ref() is not None for ref in refs)<=1
                assert not first.done() and not invocations
            finally:
                release.set()
            assert first.result(timeout=5)=={"occupied":"done"}
            # Wait only for ordinary queue drain, never invoke the stopped body.
            for _ in range(100):
                try:
                    assert run_ordinary(pool,{"fresh":lambda:1})=={"fresh":1}
                except StageCapacityError:
                    time.sleep(.01)
                else:
                    break
            else:
                pytest.fail("queue drain did not restore stage capacity")
    finally:
        pool.shutdown()
    gc.collect()
    assert not invocations and all(ref() is None for ref in refs)


def test_ordinary_serial_results_context_and_capacity_unchanged():
    pool=BoundedStageScheduler(1,1)
    try:
        marker=ContextVar("ordinary-context",default=None)

        def first():
            marker.set("transient")
            return 2

        assert run_ordinary(pool,{"z":first,"a":lambda:1})=={"a":1,"z":2}
        assert run_ordinary(pool,{"new":marker.get})=={"new":None}
    finally:
        pool.shutdown()
