"""Hardened opt-in assumption-gated 3-tier runtime intelligence router (read-only).

Architecture:
- Tier 1 (lightweight synchronous): `analyze_operational_evidence` over compact,
  SHA-256-verified `ops.*` receipts (<1 ms, deterministic, sole authority).
- Tier 2 (bounded opt-in shadow deep inference): executes inside a shared,
  Windows-compatible, killable `spawn` worker-process pool (`Tier2ShadowPool`):
    * Process-local worker cap (configured via `max_workers` or
      `OPSBLAZE_TIER2_MAX_WORKERS`, clamped to `[1, 4]`, explicitly flagged
      `scope="process_local"` so multi-process deployments account for total
      CPU/memory = `n_api_procs * max_workers`).
    * Cheap pre-admission validation of shapes, dtypes, finiteness, DAG
      acyclicity, variable labels, tenant scope, and raw byte budgets BEFORE
      acquiring any lock or worker slot.
    * **End-to-end deadline** (`deadline = time.monotonic() + timeout_s`)
      covering lock acquisition, worker spawning, pipe send, computation,
      response reception, and bounded cleanup reporting. Reports `total_caller_ms`,
      `queue_wait_ms`, `spawn_ms`, `compute_ms`, and `cleanup_ms` separately.
    * Bounded response byte inspection (`MAX_SHADOW_RESPONSE_BYTES`) and clean
      structured fallback on spawn failure, pipe errors, timeouts, or overload.
    * OS-level process termination (`terminate` -> brief wait -> `kill` ->
      `join`) on timeout — guaranteeing zero surviving background computation,
      zero leaked threads, and zero leaked child PIDs.
    * Monotonic request-ID binding preventing stale-result cross-contamination.
    * Strictly non-authoritative shadow output (`authoritative=False`,
      `overrode_tier1=False`).
- Tier 3 (isolated offline research-only): requires ALL of:
    1. Required contract booleans set strictly to `True`.
    2. A grounded `Tier3Attestation` (or matching dict) whose `verifier_id` is
       present in the caller-supplied `trusted_verifiers` registry (default
       empty — bare strings are NEVER trusted!), matching `tenant_id`, matching
       `schema_version`, non-expired UTC `expires_at`, and recomputed canonical
       SHA-256 digest matching `evidence_payload`.
    Even when fully attested, returns `ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY`
    (`promotion_eligible=False`, `authoritative=False`).

Safety invariants (immutable in every tier):
  auto_execute=False, promotion_eligible=False, real_world_effect_authorized=False.
"""

from __future__ import annotations

import atexit
import errno
import hashlib
import json
import math
import multiprocessing as mp
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal

from backend.investigator.causal_engine import InvestigationReport, analyze_operational_evidence
from backend.investigator.evidence_model import OperationalEvidenceRecord

Tier3Kind = Literal["temporal_fast", "source_basis", "resource_pareto", "hardware_forecast"]

MAX_SHADOW_WORKERS = 2
MAX_SHADOW_DIM = 16
MAX_SHADOW_FIT_ROWS = 512
MAX_SHADOW_CAL_BLOCKS = 128
MAX_SHADOW_WINDOW = 32
MAX_SHADOW_PAG_ROWS = 512
MAX_SHADOW_BYTES = 1_048_576  # 1 MiB raw array budget per shadow request
MAX_SHADOW_RESPONSE_BYTES = 524_288  # 512 KiB serialized shadow response budget
MAX_SHADOW_EDGES = 120
TIER3_SCHEMA_VERSION = "tier3-attestation-v1"
DEFAULT_SHARED_LEASE_TTL_S = 15.0
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SCM_ALLOWED_KEYS = frozenset({"fit", "calibration", "observed", "edges", "alpha"})
_PAG_ALLOWED_KEYS = frozenset({"data", "variables"})


def _configured_max_workers() -> int:
    raw = os.environ.get("OPSBLAZE_TIER2_MAX_WORKERS")
    if raw is None or not raw.strip():
        return MAX_SHADOW_WORKERS
    try:
        val = int(raw.strip())
    except ValueError:
        return MAX_SHADOW_WORKERS
    return max(1, min(4, val))


def _tier2_worker_loop(conn: Any) -> None:
    """Isolated child-process entry point (BLAS pinned to 1 thread)."""
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    import numpy as np

    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if msg is None:
            break
        req_id, payload = msg
        t_comp = time.perf_counter()
        pin = None
        try:
            if "_lease" in payload:
                pin = _worker_fence(*payload["_lease"])
            result: dict[str, Any] = {}
            scm_payload = payload.get("scm")
            if scm_payload is not None:
                from backend.investigator.scm_solver import localize_scm, summarize_scm_diagnostics

                fit = np.asarray(scm_payload["fit"], dtype=np.float64)
                cal = np.asarray(scm_payload["calibration"], dtype=np.float64)
                obs = np.asarray(scm_payload["observed"], dtype=np.float64)
                edges = [tuple(e) for e in scm_payload["edges"]]
                alpha = float(scm_payload["alpha"])
                res = localize_scm(
                    fit,
                    cal,
                    obs,
                    edges,
                    mode="bma_student_t",
                    alpha=alpha,
                    suppress_confounded_roots=True,
                )
                result["scm_shadow"] = summarize_scm_diagnostics(res)
            pag_payload = payload.get("pag")
            if pag_payload is not None:
                from backend.investigator.latent_discovery import discover_latent_pag

                data = np.asarray(pag_payload["data"], dtype=np.float64)
                variables = pag_payload.get("variables")
                pag = discover_latent_pag(data, variables=variables)
                result["pag_shadow"] = {
                    "ambiguity_status": pag.ambiguity_status,
                    "bidirected_latent_edges": [list(e) for e in pag.bidirected_latent_edges],
                    "directed_edges": [list(e) for e in pag.directed_edges],
                }
            compute_ms = round((time.perf_counter() - t_comp) * 1000.0, 3)
            encoded = json.dumps(result, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if pin is not None:
                pin.close()
                pin = None
            if len(encoded) > MAX_SHADOW_RESPONSE_BYTES:
                conn.send((req_id, "FALLBACK_RESPONSE_TOO_LARGE", {"reason": "response_exceeds_512kib", "compute_ms": compute_ms}))
            else:
                result["compute_ms"] = compute_ms
                conn.send((req_id, "SHADOW_COMPLETE", result))
        except Exception as exc:
            if pin is not None:
                pin.close()
            try:
                conn.send((
                    req_id,
                    "FALLBACK_ERROR",
                    {
                        "reason": type(exc).__name__,
                        "compute_ms": round((time.perf_counter() - t_comp) * 1000.0, 3),
                    },
                ))
            except OSError:
                break
    try:
        conn.close()
    except OSError:
        pass


class _WorkerSlot:
    __slots__ = ("proc", "conn", "busy")

    def __init__(self, proc: Any, conn: Any) -> None:
        self.proc = proc
        self.conn = conn
        self.busy = False


class Tier2ShadowPool:
    """Shared process-local bounded killable spawn-process pool with end-to-end deadlines."""

    def __init__(
        self,
        *,
        max_workers: int | None = None,
        worker_target: Callable[[Any], None] = _tier2_worker_loop,
    ) -> None:
        cap = _configured_max_workers() if max_workers is None else max_workers
        if type(cap) is not int or not 1 <= cap <= 4:
            raise ValueError("max_workers must be an int in [1, 4]")
        self._max_workers = cap
        self._worker_target = worker_target
        self._ctx = mp.get_context("spawn")
        self._lock = threading.Lock()
        self._slots: list[_WorkerSlot] = []
        self._seq = 0
        self._closed = False
        self._stats = {
            "submitted": 0,
            "completed": 0,
            "overloaded": 0,
            "timed_out": 0,
            "spawn_failed": 0,
            "terminated": 0,
            "worker_errors": 0,
            "last_cleanup_ms": 0.0,
        }

    def _spawn_slot(self) -> _WorkerSlot:
        parent_conn, child_conn = self._ctx.Pipe(duplex=True)
        try:
            proc = self._ctx.Process(target=self._worker_target, args=(child_conn,), daemon=True)
            proc.start()
        except Exception:
            for c in (parent_conn, child_conn):
                try:
                    c.close()
                except OSError:
                    pass
            raise
        child_conn.close()
        return _WorkerSlot(proc, parent_conn)

    @staticmethod
    def _terminate_slot(slot: _WorkerSlot) -> float:
        t0 = time.perf_counter()
        try:
            if slot.proc.is_alive():
                slot.proc.terminate()
                slot.proc.join(timeout=0.35)
                if slot.proc.is_alive():
                    slot.proc.kill()
                    slot.proc.join(timeout=1.0)
            else:
                slot.proc.join(timeout=0.1)
        except Exception:
            pass
        finally:
            try:
                slot.conn.close()
            except OSError:
                pass
        return (time.perf_counter() - t0) * 1000.0

    def prewarm(self, count: int = 1) -> int:
        """Optionally start up to `count` idle workers ahead of shadow calls."""
        if type(count) is not int or count < 0:
            raise ValueError("count must be a non-negative int")
        target = min(count, self._max_workers)
        started = 0
        with self._lock:
            if self._closed:
                return 0
            while len(self._slots) < target:
                try:
                    self._slots.append(self._spawn_slot())
                    started += 1
                except Exception:
                    self._stats["spawn_failed"] += 1
                    break
        return started

    def _acquire(self, deadline: float) -> tuple[_WorkerSlot | None, int, str, float, float]:
        t_q = time.perf_counter()
        wait = max(0.0, deadline - time.monotonic())
        if not self._lock.acquire(timeout=wait):
            return None, 0, "lock_deadline_exceeded", (time.perf_counter() - t_q) * 1000.0, 0.0
        queue_wait_ms = (time.perf_counter() - t_q) * 1000.0
        spawn_ms = 0.0
        try:
            if self._closed:
                return None, 0, "shadow_pool_closed", queue_wait_ms, 0.0
            alive_slots: list[_WorkerSlot] = []
            for slot in self._slots:
                if not slot.busy and not slot.proc.is_alive():
                    try:
                        slot.conn.close()
                    except OSError:
                        pass
                    continue
                alive_slots.append(slot)
            self._slots = alive_slots
            for slot in self._slots:
                if not slot.busy:
                    slot.busy = True
                    self._seq += 1
                    self._stats["submitted"] += 1
                    return slot, self._seq, "", queue_wait_ms, 0.0
            if len(self._slots) < self._max_workers:
                if time.monotonic() >= deadline:
                    return None, 0, "deadline_before_spawn", queue_wait_ms, 0.0
                t_sp = time.perf_counter()
                try:
                    slot = self._spawn_slot()
                except Exception as exc:
                    self._stats["spawn_failed"] += 1
                    return None, 0, f"spawn_failed:{type(exc).__name__}", queue_wait_ms, (time.perf_counter() - t_sp) * 1000.0
                spawn_ms = (time.perf_counter() - t_sp) * 1000.0
                slot.busy = True
                self._slots.append(slot)
                self._seq += 1
                self._stats["submitted"] += 1
                return slot, self._seq, "", queue_wait_ms, spawn_ms
            self._stats["overloaded"] += 1
            return None, 0, "shadow_pool_saturated", queue_wait_ms, 0.0
        finally:
            self._lock.release()

    def run(self, payload: dict[str, Any], *, timeout_s: float) -> dict[str, Any]:
        # End-to-end deadline starts BEFORE lock wait, spawning, IPC send, and compute.
        t_total = time.perf_counter()
        deadline = time.monotonic() + timeout_s
        slot, req_id, err_reason, queue_wait_ms, spawn_ms = self._acquire(deadline)
        if slot is None:
            if err_reason.startswith("spawn_failed:"):
                status = "FALLBACK_SPAWN_FAILED"
            elif err_reason in ("lock_deadline_exceeded", "deadline_before_spawn"):
                status = "FALLBACK_TIMEOUT"
            else:
                status = "FALLBACK_OVERLOADED"
            return {
                "status": status,
                "reason": err_reason,
                "queue_wait_ms": round(queue_wait_ms, 3),
                "spawn_ms": round(spawn_ms, 3),
                "compute_ms": 0.0,
                "cleanup_ms": 0.0,
                "total_caller_ms": round((time.perf_counter() - t_total) * 1000.0, 3),
                "latency_ms": round((time.perf_counter() - t_total) * 1000.0, 3),
                "authoritative": False,
                "overrode_tier1": False,
            }

        kill_slot = False
        cleanup_ms = 0.0
        result: dict[str, Any] | None = None
        try:
            if time.monotonic() >= deadline:
                kill_slot = True
                with self._lock:
                    self._stats["timed_out"] += 1
                result = {"status": "FALLBACK_TIMEOUT", "reason": "deadline_exhausted_during_spawn", "compute_ms": 0.0}
            else:
                slot.conn.send((req_id, payload))
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0.0:
                        kill_slot = True
                        with self._lock:
                            self._stats["timed_out"] += 1
                        result = {"status": "FALLBACK_TIMEOUT", "reason": f"exceeded_{timeout_s}s_bound", "compute_ms": 0.0}
                        break
                    if slot.conn.poll(min(remaining, 0.05)):
                        resp_id, status, body = slot.conn.recv()
                        if resp_id != req_id:
                            kill_slot = True
                            with self._lock:
                                self._stats["worker_errors"] += 1
                            result = {"status": "FALLBACK_STALE_RESPONSE", "reason": "request_id_mismatch", "compute_ms": 0.0}
                            break
                        result = dict(body)
                        result["status"] = status
                        result["request_id"] = req_id
                        result.setdefault("compute_ms", 0.0)
                        with self._lock:
                            if status == "SHADOW_COMPLETE":
                                self._stats["completed"] += 1
                            else:
                                self._stats["worker_errors"] += 1
                        break
        except (EOFError, BrokenPipeError, OSError, ValueError, TypeError) as exc:
            kill_slot = True
            with self._lock:
                self._stats["worker_errors"] += 1
            result = {"status": "FALLBACK_ERROR", "reason": type(exc).__name__, "compute_ms": 0.0}
        finally:
            if kill_slot:
                cleanup_ms = self._terminate_slot(slot)
                with self._lock:
                    if slot in self._slots:
                        self._slots.remove(slot)
                    self._stats["terminated"] += 1
                    self._stats["last_cleanup_ms"] = round(cleanup_ms, 3)
            else:
                with self._lock:
                    slot.busy = False

        total_ms = round((time.perf_counter() - t_total) * 1000.0, 3)
        assert result is not None
        result.update(
            queue_wait_ms=round(queue_wait_ms, 3),
            spawn_ms=round(spawn_ms, 3),
            cleanup_ms=round(cleanup_ms, 3),
            total_caller_ms=total_ms,
            latency_ms=total_ms,
            authoritative=False,
            overrode_tier1=False,
        )
        return result

    def stats(self) -> dict[str, Any]:
        with self._lock:
            alive = sum(1 for s in self._slots if s.proc.is_alive())
            busy = sum(1 for s in self._slots if s.busy)
            return {
                "scope": "process_local",
                "pid": os.getpid(),
                "max_workers": self._max_workers,
                "alive_workers": alive,
                "busy_workers": busy,
                "closed": self._closed,
                **self._stats,
            }

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            slots = list(self._slots)
            self._slots.clear()
        for slot in slots:
            if slot.proc.is_alive():
                try:
                    slot.conn.send(None)
                    slot.proc.join(timeout=0.25)
                except (OSError, BrokenPipeError):
                    pass
            cleanup_ms = self._terminate_slot(slot)
            with self._lock:
                self._stats["last_cleanup_ms"] = round(cleanup_ms, 3)


_DEFAULT_POOL_LOCK = threading.Lock()
_DEFAULT_POOL: Tier2ShadowPool | None = None


def _get_default_pool() -> Tier2ShadowPool:
    global _DEFAULT_POOL
    with _DEFAULT_POOL_LOCK:
        if _DEFAULT_POOL is None or _DEFAULT_POOL.stats()["closed"]:
            _DEFAULT_POOL = Tier2ShadowPool()
        return _DEFAULT_POOL


def prewarm_tier2_pool(count: int = 1) -> int:
    return _get_default_pool().prewarm(count=count)


def get_tier2_pool_stats() -> dict[str, Any]:
    with _DEFAULT_POOL_LOCK:
        if _DEFAULT_POOL is None:
            return {
                "scope": "process_local",
                "pid": os.getpid(),
                "max_workers": _configured_max_workers(),
                "alive_workers": 0,
                "busy_workers": 0,
                "closed": False,
                "submitted": 0,
                "completed": 0,
                "overloaded": 0,
                "timed_out": 0,
                "spawn_failed": 0,
                "terminated": 0,
                "worker_errors": 0,
                "last_cleanup_ms": 0.0,
            }
        return _DEFAULT_POOL.stats()


def shutdown_tier2_pool() -> None:
    global _DEFAULT_POOL
    with _DEFAULT_POOL_LOCK:
        pool = _DEFAULT_POOL
        _DEFAULT_POOL = None
    if pool is not None:
        pool.shutdown()


atexit.register(shutdown_tier2_pool)


def _validate_numeric_array(arr: Any, np: Any, *, expected_ndim: int, name: str) -> tuple[bool, str]:
    if not isinstance(arr, np.ndarray):
        return False, f"{name}_not_ndarray"
    if arr.ndim != expected_ndim:
        return False, f"{name}_bad_ndim"
    if arr.dtype.kind not in ("f", "i", "u"):
        return False, f"{name}_non_numeric_dtype"
    return True, ""


def _validate_shadow_payload(
    scm_inputs: dict[str, Any] | None,
    pag_inputs: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Cheap strict pre-admission validation BEFORE acquiring any lock or worker slot."""
    import numpy as np

    if scm_inputs is None and pag_inputs is None:
        return None, {"status": "FALLBACK_NO_CONTINUOUS_TELEMETRY", "reason": "live_ops_snapshots_lack_history_matrices"}

    total_bytes = 0
    payload: dict[str, Any] = {}

    if scm_inputs is not None:
        if not isinstance(scm_inputs, dict):
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "scm_inputs_not_dict"}
        if set(scm_inputs.keys()) - _SCM_ALLOWED_KEYS:
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "scm_unknown_keys"}
        fit = scm_inputs.get("fit")
        cal = scm_inputs.get("calibration")
        obs = scm_inputs.get("observed")
        edges = scm_inputs.get("edges")
        alpha = scm_inputs.get("alpha", 0.025)
        if type(alpha) not in (int, float) or not math.isfinite(alpha) or not 0.001 <= alpha <= 0.25:
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "invalid_alpha"}
        for arr, nd, nm in ((fit, 2, "fit"), (cal, 3, "calibration"), (obs, 2, "observed")):
            ok, why = _validate_numeric_array(arr, np, expected_ndim=nd, name=nm)
            if not ok:
                return None, {"status": "FALLBACK_INVALID_INPUT", "reason": why}
            total_bytes += int(arr.nbytes)
        if total_bytes > MAX_SHADOW_BYTES:
            return None, {"status": "FALLBACK_BOUNDED_COST", "reason": "byte_budget_exceeded"}
        n, d = fit.shape
        m, w, dc = cal.shape
        if n < 32 or m < 19 or w < 4:
            return None, {"status": "FALLBACK_INSUFFICIENT_HISTORY", "reason": "minimum_sample_contract_unmet"}
        if d < 2 or dc != d or obs.shape != (w, d):
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "dimension_mismatch_or_out_of_bounds"}
        if d > MAX_SHADOW_DIM or n > MAX_SHADOW_FIT_ROWS or m > MAX_SHADOW_CAL_BLOCKS or w > MAX_SHADOW_WINDOW:
            return None, {"status": "FALLBACK_BOUNDED_COST", "reason": "dimension_or_history_exceeds_tier2_limit"}
        if not isinstance(edges, (list, tuple)) or len(edges) > MAX_SHADOW_EDGES:
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "invalid_edges_container"}
        clean_edges: list[tuple[int, int]] = []
        seen_edges: set[tuple[int, int]] = set()
        preds: dict[int, set[int]] = {i: set() for i in range(d)}
        for edge in edges:
            if (
                not isinstance(edge, (list, tuple))
                or len(edge) != 2
                or type(edge[0]) is not int
                or type(edge[1]) is not int
            ):
                return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "malformed_edge_entry"}
            u, v = edge
            if not (0 <= u < d and 0 <= v < d) or u == v or (u, v) in seen_edges:
                return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "invalid_or_duplicate_edge"}
            seen_edges.add((u, v))
            clean_edges.append((u, v))
            preds[v].add(u)
        try:
            tuple(TopologicalSorter(preds).static_order())
        except CycleError:
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "cyclic_dag_edges"}
        if not (np.isfinite(fit).all() and np.isfinite(cal).all() and np.isfinite(obs).all()):
            return None, {"status": "FALLBACK_NON_FINITE", "reason": "non_finite_telemetry"}
        payload["scm"] = {
            "fit": np.asarray(fit, dtype=np.float64),
            "calibration": np.asarray(cal, dtype=np.float64),
            "observed": np.asarray(obs, dtype=np.float64),
            "edges": clean_edges,
            "alpha": float(alpha),
        }

    if pag_inputs is not None:
        if not isinstance(pag_inputs, dict):
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "pag_inputs_not_dict"}
        if set(pag_inputs.keys()) - _PAG_ALLOWED_KEYS:
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "pag_unknown_keys"}
        data = pag_inputs.get("data")
        ok, why = _validate_numeric_array(data, np, expected_ndim=2, name="pag_data")
        if not ok:
            return None, {"status": "FALLBACK_INVALID_INPUT", "reason": why}
        total_bytes += int(data.nbytes)
        if total_bytes > MAX_SHADOW_BYTES:
            return None, {"status": "FALLBACK_BOUNDED_COST", "reason": "byte_budget_exceeded"}
        pn, pd = data.shape
        if pn < 20 or pd < 2:
            return None, {"status": "FALLBACK_INSUFFICIENT_HISTORY", "reason": "invalid_pag_matrix"}
        if pd > MAX_SHADOW_DIM or pn > MAX_SHADOW_PAG_ROWS:
            return None, {"status": "FALLBACK_BOUNDED_COST", "reason": "pag_exceeds_tier2_limit"}
        variables = pag_inputs.get("variables")
        clean_vars: tuple[str, ...] | None = None
        if variables is not None:
            if not isinstance(variables, (list, tuple)) or len(variables) != pd:
                return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "variables_length_mismatch"}
            if any(not isinstance(v, str) or not 1 <= len(v) <= 64 for v in variables) or len(set(variables)) != pd:
                return None, {"status": "FALLBACK_INVALID_INPUT", "reason": "invalid_or_duplicate_variables"}
            clean_vars = tuple(variables)
        if not np.isfinite(data).all():
            return None, {"status": "FALLBACK_NON_FINITE", "reason": "non_finite_pag_data"}
        payload["pag"] = {
            "data": np.asarray(data, dtype=np.float64),
            "variables": clean_vars,
        }

    return payload, None


def canonical_evidence_digest(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hex digest bound by grounded Tier 3 attestations."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _try_lock(path: str) -> Any:
    """Locks live on a stable file descriptor. No expiry, unlink, or PID inference."""
    handle = open(path, "a+b")
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EACCES, errno.EAGAIN):
            return None
        raise


def _busy(path: str) -> bool:
    handle = _try_lock(path)
    if handle is None:
        return True
    handle.close()
    return False


def _metadata(path: str) -> dict[str, Any]:
    with open(path, "rb") as f:
        data = json.loads(f.read(4096))
    if not isinstance(data, dict) or not isinstance(data.get("tenant_id"), str) or type(data.get("pid")) is not int:
        raise ValueError("invalid slot metadata")
    return data


def _worker_fence(path: str, token: str) -> Any:
    # The caller can disappear between sending and computation. Pin this slot
    # first, then check ownership. A stale queued request cannot run on reuse.
    pin = _try_lock(path + ".worker")
    if pin is None:
        raise RuntimeError("worker slot busy")
    try:
        if not _busy(path + ".owner") or _metadata(path).get("token") != token:
            raise RuntimeError("stale worker lease")
        return pin
    except BaseException:
        pin.close()
        raise


class SharedTier2LeaseCoordinator:
    """Host-local active computation cap, independent of idle pool size.

    Use a private local directory and drain legacy O_EXCL workers before rollout.
    Ownership is a kernel lock, never a wall clock, PID or JSON field. The TTL
    argument remains accepted for compatibility and cannot preempt live work.
    """
    def __init__(
        self,
        lease_dir: str | os.PathLike[str],
        *,
        global_max_workers: int = MAX_SHADOW_WORKERS,
        per_tenant_max_workers: int | None = None,
        lease_ttl_s: float = DEFAULT_SHARED_LEASE_TTL_S,
    ) -> None:
        if type(global_max_workers) is not int or not 1 <= global_max_workers <= 16:
            raise ValueError("global_max_workers must be an int in [1, 16]")
        cap_t = max(1, global_max_workers // 2) if per_tenant_max_workers is None else per_tenant_max_workers
        if type(cap_t) is not int or not 1 <= cap_t <= global_max_workers:
            raise ValueError("per_tenant_max_workers must lie in [1, global_max_workers]")
        if type(lease_ttl_s) not in (int, float) or not math.isfinite(lease_ttl_s) or not 0.2 <= lease_ttl_s <= 300.0:
            raise ValueError("lease_ttl_s must lie in [0.2, 300.0]")
        self.lease_dir = os.path.abspath(lease_dir)
        os.makedirs(self.lease_dir, exist_ok=True)
        self.global_max_workers = global_max_workers
        self.per_tenant_max_workers = cap_t
        self.lease_ttl_s = float(lease_ttl_s)

        self._owned: dict[tuple[str, str], Any] = {}

    def _inventory(self) -> tuple[dict[str, int], list[int], str | None]:
        tenants: dict[str, int] = {}
        pids: list[int] = []
        free = None
        for idx in range(self.global_max_workers):
            path = os.path.join(self.lease_dir, f"shadow_{idx}.json")
            if _busy(path + ".owner") or _busy(path + ".worker"):
                data = _metadata(path)
                tenant = data["tenant_id"]
                tenants[tenant] = tenants.get(tenant, 0) + 1
                pids.append(data["pid"])
            elif free is None:
                free = path
        return tenants, pids, free

    def _guard(self, wait: float) -> Any:
        limit = time.monotonic() + min(wait, 0.1)
        while True:
            guard = _try_lock(os.path.join(self.lease_dir, "shadow.guard"))
            if guard is not None:
                break
            if time.monotonic() >= limit:
                raise TimeoutError("shadow admission busy")
            time.sleep(.001)
        try:
            # All cooperating processes must agree on both caps.
            config = os.path.join(self.lease_dir, "shadow.limits")
            expected = f"{self.global_max_workers},{self.per_tenant_max_workers}"
            try:
                with open(config, encoding="ascii") as f:
                    if f.read(32) != expected:
                        raise ValueError("inconsistent lease limits")
            except FileNotFoundError:
                with open(config + ".tmp", "w", encoding="ascii") as f:
                    f.write(expected)
                os.replace(config + ".tmp", config)
            return guard
        except BaseException:
            guard.close()
            raise

    def try_acquire(self, tenant_id: str, *, wait: float = .1) -> tuple[str | None, str | None, str]:
        tenant = tenant_id or "_global"
        if not isinstance(tenant, str) or len(tenant) > 64:
            return None, None, "invalid_tenant"
        try:
            with self._guard(wait):
                tenants, _, path = self._inventory()
                if tenants.get(tenant, 0) >= self.per_tenant_max_workers:
                    return None, None, "tenant_shared_quota_exhausted"
                if path is None:
                    return None, None, "global_shared_capacity_exhausted"
                token = uuid.uuid4().hex
                # Publish before locking the owner byte. Even a delayed old
                # worker that pins the worker byte sees the replacement token.
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"pid": os.getpid(), "tenant_id": tenant, "token": token}, f)
                handle = _try_lock(path + ".owner")
                if handle is None:
                    return None, None, "global_shared_capacity_exhausted"
                try:
                    self._owned[path, token] = handle
                except BaseException:
                    handle.close()
                    raise
                return path, token, ""
        except (OSError, ValueError) as exc:
            return None, None, f"lease_io_error:{type(exc).__name__}"

    def release(self, slot_path: str | None, token: str | None) -> bool:
        if not slot_path or not token:
            return False
        handle = self._owned.pop((slot_path, token), None)
        if handle is None:
            return False
        handle.close()
        return True

    def snapshot(self) -> dict[str, Any]:
        with self._guard(.1):
            active_by_tenant, active_pids, _ = self._inventory()
        return {
            "scope": "host_shared_lease_dir",
            "global_max_workers": self.global_max_workers,
            "per_tenant_max_workers": self.per_tenant_max_workers,
            "active_slots": len(active_pids),
            "active_pids": sorted(set(active_pids)),
            "active_by_tenant": active_by_tenant,
            "stale_files": 0,
        }


def _configured_shared_coordinator() -> SharedTier2LeaseCoordinator | None:
    ldir = os.environ.get("OPSBLAZE_TIER2_LEASE_DIR")
    if not ldir or not ldir.strip():
        return None
    raw_g = os.environ.get("OPSBLAZE_TIER2_GLOBAL_MAX_WORKERS")
    raw_t = os.environ.get("OPSBLAZE_TIER2_TENANT_MAX_WORKERS")
    try:
        g_cap = max(1, min(16, int(raw_g))) if raw_g and raw_g.strip() else MAX_SHADOW_WORKERS
    except ValueError:
        g_cap = MAX_SHADOW_WORKERS
    try:
        t_cap = max(1, min(g_cap, int(raw_t))) if raw_t and raw_t.strip() else None
    except ValueError:
        t_cap = None
    return SharedTier2LeaseCoordinator(ldir.strip(), global_max_workers=g_cap, per_tenant_max_workers=t_cap)


def run_tier2_shadow_only(
    *,
    scm_inputs: dict[str, Any] | None = None,
    pag_inputs: dict[str, Any] | None = None,
    timeout_s: float = 2.0,
    tenant_id: str | None = None,
    coordinator: SharedTier2LeaseCoordinator | None = None,
    pool: Tier2ShadowPool | None = None,
) -> dict[str, Any]:
    """Run validated, bounded, killable Tier 2 shadow inference (never authoritative)."""
    if type(timeout_s) not in (int, float) or not math.isfinite(timeout_s) or not 0.05 <= timeout_s <= 10.0:
        raise ValueError("tier2_timeout_s must lie in [0.05, 10.0]")
    t0 = time.perf_counter()
    deadline = time.monotonic() + float(timeout_s)
    payload, reject = _validate_shadow_payload(scm_inputs, pag_inputs)
    if reject is not None:
        return {**reject, "authoritative": False, "overrode_tier1": False}

    try:
        coord = coordinator if coordinator is not None else _configured_shared_coordinator()
    except (ValueError, OSError):
        return {"status": "FALLBACK_OVERLOADED", "reason": "lease_directory_unavailable",
                "authoritative": False, "overrode_tier1": False}
    lease_slot: str | None = None
    lease_token: str | None = None
    lease_wait_ms = 0.0
    if coord is not None:
        lease_slot, lease_token, lease_err = coord.try_acquire(tenant_id or "_global", wait=max(0.0, deadline - time.monotonic()))
        lease_wait_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        if lease_slot is None:
            status = "FALLBACK_TENANT_QUOTA" if "tenant" in lease_err else "FALLBACK_OVERLOADED"
            return {
                "status": status,
                "reason": lease_err,
                "governance_scope": "host_shared_lease_dir",
                "lease_wait_ms": lease_wait_ms,
                "total_caller_ms": lease_wait_ms,
                "latency_ms": lease_wait_ms,
                "authoritative": False,
                "overrode_tier1": False,
            }
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return {
                "status": "FALLBACK_TIMEOUT",
                "reason": "deadline_exhausted_during_lease_acquire",
                "governance_scope": "host_shared_lease_dir" if coord is not None else "process_local",
                "lease_wait_ms": lease_wait_ms,
                "total_caller_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                "authoritative": False,
                "overrode_tier1": False,
            }
        active_pool = _get_default_pool() if pool is None else pool
        if coord is not None:
            payload = {**payload, "_lease": (lease_slot, lease_token)}
        res = active_pool.run(payload, timeout_s=remaining)
        res["governance_scope"] = "host_shared_lease_dir" if coord is not None else "process_local"
        res["lease_wait_ms"] = lease_wait_ms
    finally:
        if coord is not None:
            coord.release(lease_slot, lease_token)
    elapsed = round((time.perf_counter() - t0) * 1000, 3)
    if time.monotonic() > deadline and res["status"] == "SHADOW_COMPLETE":
        res = {"status": "FALLBACK_TIMEOUT", "reason": "late_response_discarded",
               "authoritative": False, "overrode_tier1": False, "governance_scope": res["governance_scope"]}
    res.update(total_caller_ms=elapsed, latency_ms=elapsed)
    return res


def evaluate_tiered_investigation(
    records: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime | None = None,
    tenant_id: str | None = None,
    enable_tier2_shadow: bool = False,
    scm_inputs: dict[str, Any] | None = None,
    pag_inputs: dict[str, Any] | None = None,
    tier2_timeout_s: float = 2.0,
    tier3_request: Tier3Kind | None = None,
    tier3_contracts_verified: dict[str, bool] | None = None,
    tier3_attestation: dict[str, Any] | None = None,
    tier3_trusted_verifiers: Collection[str] | None = None,
    tier3_evidence_payload: dict[str, Any] | None = None,
    _pool: Tier2ShadowPool | None = None,
) -> dict[str, Any]:
    """Run Tier 1 synchronously, optional bounded Tier 2 shadow, and explicit Tier 3 gates."""
    if type(enable_tier2_shadow) is not bool:
        raise ValueError("enable_tier2_shadow must be boolean")
    if type(tier2_timeout_s) not in (int, float) or not math.isfinite(tier2_timeout_s) or not 0.05 <= tier2_timeout_s <= 10.0:
        raise ValueError("tier2_timeout_s must lie in [0.05, 10.0]")
    if tenant_id is not None:
        if not isinstance(tenant_id, str) or not 1 <= len(tenant_id) <= 64:
            raise ValueError("invalid tenant_id")
        for rec in records:
            rec_tenant = rec.metadata.get("tenant_id") if isinstance(rec.metadata, dict) else None
            if rec_tenant is not None and rec_tenant != tenant_id:
                raise ValueError("cross-tenant evidence record rejected")

    t0 = time.perf_counter()
    tier1_report: InvestigationReport = analyze_operational_evidence(records, now=now)
    tier1_ms = (time.perf_counter() - t0) * 1000.0

    result: dict[str, Any] = {
        "tier1": {
            "status": "ACTIVE_READ_ONLY",
            "decision": tier1_report.decision,
            "root_causes": list(tier1_report.root_causes),
            "abstention_reasons": list(tier1_report.abstention_reasons),
            "latency_ms": round(tier1_ms, 3),
        },
        "tier2_shadow": {
            "status": "DISABLED",
            "authoritative": False,
            "overrode_tier1": False,
        },
        "tier3_research": {
            "status": "NOT_REQUESTED" if tier3_request is None else "BLOCKED_MISSING_CONTRACT",
            "authoritative": False,
        },
        "auto_execute": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }

    if enable_tier2_shadow:
        result["tier2_shadow"] = run_tier2_shadow_only(
            scm_inputs=scm_inputs,
            pag_inputs=pag_inputs,
            timeout_s=float(tier2_timeout_s),
            tenant_id=tenant_id,
            pool=_pool,
        )

    if tier3_request is not None:
        result["tier3_research"] = _check_tier3_gate(
            tier3_request,
            tier3_contracts_verified or {},
            tier3_attestation,
            trusted_verifiers=tier3_trusted_verifiers,
            evidence_payload=tier3_evidence_payload,
            tenant_id=tenant_id,
            now=now,
        )

    return result


_TIER3_REQUIRED_CONTRACTS: dict[Tier3Kind, tuple[str, ...]] = {
    "temporal_fast": (
        "stationary_linear_gaussian",
        "calibrated_replicate_drivers",
        "noninformative_missingness",
        "history_250_to_1800",
    ),
    "source_basis": (
        "grounded_dag_family",
        "authorized_active_stimulus",
        "verified_restoration_design",
        "integer_error_bounds",
    ),
    "resource_pareto": (
        "integer_susceptibility_bounds",
        "integer_spill_and_drift_bounds",
        "nonexposed_calibrated_reference",
    ),
    "hardware_forecast": (
        "untouched_chronological_holdout",
        "precursor_signal_qualified",
    ),
}


def _check_tier3_gate(
    kind: Tier3Kind,
    verified: dict[str, bool],
    attestation: dict[str, Any] | None,
    *,
    trusted_verifiers: Collection[str] | None,
    evidence_payload: dict[str, Any] | None,
    tenant_id: str | None,
    now: datetime | None,
) -> dict[str, Any]:
    required = _TIER3_REQUIRED_CONTRACTS.get(kind)
    if required is None:
        return {"status": "BLOCKED_UNKNOWN_TIER3_KIND", "authoritative": False, "promotion_eligible": False}
    missing = [key for key in required if verified.get(key) is not True]
    if missing:
        return {
            "status": "BLOCKED_MISSING_CONTRACT",
            "kind": kind,
            "missing_contracts": missing,
            "authoritative": False,
            "promotion_eligible": False,
        }
    if (
        not isinstance(attestation, dict)
        or not isinstance(attestation.get("verifier_id"), str)
        or not 1 <= len(attestation["verifier_id"].strip()) <= 128
        or not isinstance(attestation.get("evidence_sha256"), str)
        or _SHA256_HEX_RE.fullmatch(attestation["evidence_sha256"]) is None
    ):
        return {
            "status": "BLOCKED_UNVERIFIED_ATTESTATION",
            "kind": kind,
            "missing_contracts": [],
            "authoritative": False,
            "promotion_eligible": False,
        }
    vid = attestation["verifier_id"].strip()
    digest = attestation["evidence_sha256"]
    # Format alone is never proof: require explicit verifier trust, schema version,
    # expiry freshness, tenant binding, and recomputed canonical digest when grounded.
    if not trusted_verifiers or vid not in trusted_verifiers:
        return {
            "status": "BLOCKED_UNRECOGNIZED_VERIFIER",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    if attestation.get("schema_version") != TIER3_SCHEMA_VERSION:
        return {
            "status": "BLOCKED_SCHEMA_MISMATCH",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    att_tenant = attestation.get("tenant_id")
    if tenant_id is not None and att_tenant != tenant_id:
        return {
            "status": "BLOCKED_TENANT_MISMATCH",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    raw_exp = attestation.get("expires_at")
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    if not isinstance(raw_exp, str):
        return {
            "status": "BLOCKED_STALE_ATTESTATION",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    try:
        exp_dt = datetime.fromisoformat(raw_exp.replace("Z", "+00:00"))
        if exp_dt.tzinfo is None or exp_dt.astimezone(UTC) <= ref_now:
            return {
                "status": "BLOCKED_STALE_ATTESTATION",
                "kind": kind,
                "authoritative": False,
                "promotion_eligible": False,
            }
    except ValueError:
        return {
            "status": "BLOCKED_STALE_ATTESTATION",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    if not isinstance(evidence_payload, dict):
        return {
            "status": "BLOCKED_UNBOUND_DIGEST",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    try:
        computed = canonical_evidence_digest(evidence_payload)
    except (TypeError, ValueError):
        return {
            "status": "BLOCKED_UNBOUND_DIGEST",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    if computed != digest:
        return {
            "status": "BLOCKED_DIGEST_MISMATCH",
            "kind": kind,
            "authoritative": False,
            "promotion_eligible": False,
        }
    # Even when contracts and digest are fully verified, production promotion remains gated off.
    return {
        "status": "ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY",
        "kind": kind,
        "missing_contracts": [],
        "verifier_id": vid,
        "evidence_sha256": digest,
        "schema_version": TIER3_SCHEMA_VERSION,
        "authoritative": False,
        "promotion_eligible": False,
    }
