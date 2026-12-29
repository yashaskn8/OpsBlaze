"""Research-only, receipt-bound log symptom localization on matched templates.

No raw log text, response actions, fault labels or production registration.
One observed template per fixed block is an opportunity, not an independent
request nor a measurement of the underlying service error rate.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from math import isfinite
from statistics import mean

from backend.evaluation.causal_evidence_contract import valid_identifier
from backend.evaluation.observation_bounds import observed_rate_bounds


MAX_ROWS = 500_000
MAX_CELLS = 131_072
MAX_BLOCKS = 1_200
MAX_SERVICES = 500
ARMS = ("matched_template", "matched_unweighted", "pooled_templates", "typed_lines", "line_volume")
_TEXT_LEVELS = {"TRACE": False, "DEBUG": False, "INFO": False, "WARN": False,
                "WARNING": False, "ERROR": True, "FATAL": True, "CRITICAL": True}


def _token(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(x in "0123456789abcdef" for x in value)


def _clock(value: object) -> bool:
    return type(value) in (int, float) and -253402300799 <= value <= 253402300799 and isfinite(value)


@dataclass(frozen=True, slots=True)
class LogWindow:
    case_token: str
    reference_start_s: float
    boundary_s: float
    query_end_s: float
    block_seconds: int

    def __post_init__(self):
        if (not _token(self.case_token)
                or not all(_clock(v) for v in (self.reference_start_s, self.boundary_s, self.query_end_s))
                or not self.reference_start_s < self.boundary_s < self.query_end_s
                or type(self.block_seconds) is not int or not 1 <= self.block_seconds <= 3600):
            raise ValueError("invalid log contrast window")
        a = (self.boundary_s - self.reference_start_s) / self.block_seconds
        b = (self.query_end_s - self.boundary_s) / self.block_seconds
        if not a.is_integer() or not b.is_integer() or min(a, b) < 3 or a + b > MAX_BLOCKS:
            raise ValueError("require at least three full, bounded blocks on each side")

    @property
    def block_counts(self) -> tuple[int, int]:
        return (int((self.boundary_s - self.reference_start_s) / self.block_seconds),
                int((self.query_end_s - self.boundary_s) / self.block_seconds))


@dataclass(frozen=True, slots=True)
class TypedLogSeverity:
    """Fields already identified by the source schema, not parsed from message text."""
    otel_number: int | None = None
    text_level: str | None = None


def explicit_error(sev: object) -> bool | None:
    """Known typed severity, never a guess from a message or a protocol number."""
    if not isinstance(sev, TypedLogSeverity):
        return None
    raw = sev.otel_number
    if raw is not None and (type(raw) is not int or not 0 <= raw <= 24):
        return None
    numeric = raw >= 17 if raw else None
    text = sev.text_level
    if text is not None and (not isinstance(text, str) or len(text) > 16):
        return None
    named = _TEXT_LEVELS.get((text or "").upper())
    if numeric is not None and named is not None and numeric != named:
        return None
    return numeric if numeric is not None else named


@dataclass(frozen=True, slots=True)
class ProjectedLog:
    case_token: str
    service: str
    template_token: str
    event_s: float
    receipt_s: float | None
    severity: TypedLogSeverity


@dataclass(frozen=True, slots=True)
class LogBlock:
    service: str
    phase: int
    slot: int
    total_lines: int
    known_lines: int
    error_lines: int
    # state -1 unknown, 0 observed nonerrors only, 1 at least one explicit error
    template_states: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class LogPanel:
    window: LogWindow
    clock_policy: str
    blocks: tuple[LogBlock, ...]
    scanned: int
    admitted: int
    invalid: int
    wrong_scope: int
    out_of_window: int
    clock_unavailable: int
    clock_invalid: int
    late: int
    budget_reached: bool


def project_logs(
    observations: Iterable[ProjectedLog], window: LogWindow, *,
    max_rows: int = MAX_ROWS, require_receipt_clock: bool = True
) -> LogPanel:
    """Bound row scans and template cells before any statistical comparison."""
    if (not isinstance(window, LogWindow) or type(max_rows) is not int
            or not 1 <= max_rows <= MAX_ROWS or type(require_receipt_clock) is not bool):
        raise ValueError("invalid projected log input contract")
    slots: dict[tuple[str, int, int], dict[str, int]] = {}
    counts: dict[tuple[str, int, int], list[int]] = defaultdict(lambda: [0, 0, 0])
    counters = Counter(scanned=0, admitted=0, invalid=0, wrong_scope=0, out_of_window=0,
                       clock_unavailable=0, clock_invalid=0, late=0)
    template_cells = 0
    services: set[str] = set()
    block_counts = window.block_counts
    for row in islice(observations, max_rows):
        counters["scanned"] += 1
        if not isinstance(row, ProjectedLog):
            counters["invalid"] += 1
            continue
        if row.case_token != window.case_token:
            counters["wrong_scope"] += 1
            continue
        if not valid_identifier(row.service, 128) or not _token(row.template_token) or not _clock(row.event_s):
            counters["invalid"] += 1
            continue
        time = row.event_s
        if not window.reference_start_s <= time < window.query_end_s:
            counters["out_of_window"] += 1
            continue
        phase = int(time >= window.boundary_s)
        start = window.boundary_s if phase else window.reference_start_s
        end = window.query_end_s if phase else window.boundary_s
        receipt = row.receipt_s
        if receipt is None:
            if require_receipt_clock:
                counters["clock_unavailable"] += 1
                continue
        elif not _clock(receipt) or receipt < time:
            counters["clock_invalid"] += 1
            continue
        elif receipt >= end:
            counters["late"] += 1
            continue
        slot = int((time - start) // window.block_seconds)
        if not 0 <= slot < block_counts[phase]:
            counters["clock_invalid"] += 1
            continue
        services.add(row.service)
        if len(services) > MAX_SERVICES:
            raise ValueError("log candidate budget exceeded")
        key = row.service, phase, slot
        cell = slots.setdefault(key, {})
        if row.template_token not in cell:
            template_cells += 1
            if template_cells > MAX_CELLS:
                raise ValueError("log template/block budget exceeded")
        outcome = explicit_error(row.severity)
        # Unknown never clears a known positive nor acts as a known negative.
        # A single error is a witness even if other records of the same
        # template in the same block have unknown or lower severities.
        prev = cell.get(row.template_token)
        state = -1 if outcome is None else int(outcome)
        if prev is not None:
            state = 1 if 1 in (state, prev) else (-1 if -1 in (state, prev) else 0)
        cell[row.template_token] = state
        cnt = counts[key]
        cnt[0] += 1
        cnt[1] += outcome is not None
        cnt[2] += outcome is True
        counters["admitted"] += 1
    blocks = tuple(LogBlock(*key, *counts[key], tuple(sorted(cell.items()))) for key, cell in sorted(slots.items()))
    return LogPanel(window, "receipt_bound" if require_receipt_clock else "event_time_only",
                    blocks, **counters, budget_reached=counters["scanned"] == max_rows)


def _validated_blocks(panel: LogPanel) -> dict[str, list[list[LogBlock]]]:
    count_names = ("invalid", "wrong_scope", "out_of_window", "clock_unavailable", "clock_invalid", "late")
    if (type(panel.budget_reached) is not bool or panel.budget_reached
            or any(type(v) is not int or not 0 <= v <= MAX_ROWS for v in
                   (panel.scanned, panel.admitted, *(getattr(panel, k) for k in count_names)))
            or panel.scanned >= MAX_ROWS or panel.wrong_scope != 0 or panel.scanned !=
            panel.admitted + sum(getattr(panel, k) for k in count_names)
            or not isinstance(panel.blocks, tuple) or len(panel.blocks) > MAX_CELLS):
        raise ValueError("unqualified or inconsistent log receipt")
    out: dict[str, list[list[LogBlock]]] = defaultdict(lambda: [[], []])
    slots = set()
    total = cells = 0
    for block in panel.blocks:
        if (not isinstance(block, LogBlock) or not valid_identifier(block.service, 128)
                or type(block.phase) is not int or block.phase not in (0, 1)
                or type(block.slot) is not int or not 0 <= block.slot < panel.window.block_counts[block.phase]
                or not isinstance(block.template_states, tuple) or not 1 <= len(block.template_states) <= MAX_CELLS
                or observed_rate_bounds(block.error_lines, block.known_lines, block.total_lines) is None
                or block.total_lines > panel.admitted):
            raise ValueError("inconsistent log block")
        key = (block.service, block.phase, block.slot)
        if key in slots:
            raise ValueError("duplicate log block")
        slots.add(key)
        templates = set()
        state_counts = Counter()
        for pair in block.template_states:
            if (not isinstance(pair, tuple) or len(pair) != 2 or not _token(pair[0])
                    or pair[0] in templates or type(pair[1]) is not int or pair[1] not in (-1, 0, 1)):
                raise ValueError("invalid template state")
            templates.add(pair[0])
            state_counts[pair[1]] += 1
        if (state_counts[1] > block.error_lines or state_counts[0] > block.known_lines - block.error_lines
                or state_counts[-1] > block.total_lines - block.known_lines):
            raise ValueError("template state lacks measured line witness")
        cells += len(templates)
        total += block.total_lines
        out[block.service][block.phase].append(block)
        if cells > MAX_CELLS or total > panel.admitted or len(out) > MAX_SERVICES:
            raise ValueError("log receipt exceeds measured counts")
    if total != panel.admitted:
        raise ValueError("log receipt missing admitted observations")
    return out


def _bound(states: list[int]) -> tuple[float, float]:
    return observed_rate_bounds(states.count(1), len(states) - states.count(-1), len(states))


def _pooled_bound(block: LogBlock, template: bool) -> tuple[float, float]:
    if template:
        return _bound([state for _, state in block.template_states])
    return observed_rate_bounds(block.error_lines, block.known_lines, block.total_lines)


def _lower_change(ref, query) -> float:
    """Identified positive increase over observed blocks, no iid p-value."""
    return max(0., mean(x[0] for x in query) - mean(x[1] for x in ref))


def _decide(scores: dict[str, float]) -> dict:
    ranking = sorted((s for s in scores if scores[s] > 0.), key=lambda s: (-scores[s], s))
    if not ranking:
        return dict(ranking=[], selected=[], tied_top=0, strength=None)
    best = scores[ranking[0]]
    # A fixed majority-effect threshold and near alternatives; not calibrated
    # confidence or a forced single/known number of roots.
    selected = [s for s in ranking if scores[s] >= .5 and best - scores[s] <= .05]
    return dict(ranking=ranking, selected=selected, tied_top=sum(abs(scores[s]-best) <= 1e-12 for s in ranking),
                strength=best)


def rank_observed_log_case(
    candidates: Iterable[str], panel: LogPanel, *, expected: LogWindow,
    allow_event_time_only: bool = False,
) -> dict:
    """Separate opt-in comparator; rejected context contributes no diagnosis.

    Candidate compares the same observed template across phases by a positive
    lower bound and overlap in observed blocks. All matched simple baselines are
    returned on identical rows. No topology or claimed causal proof.
    """
    if isinstance(candidates, (str, bytes)):
        raise ValueError("expected candidate collection, not a single string")
    roster = tuple(islice(candidates, MAX_SERVICES + 1))
    if (len(roster) > MAX_SERVICES or not all(valid_identifier(s, 128) for s in roster)
            or len(set(roster)) != len(roster) or not isinstance(expected, LogWindow)
            or type(allow_event_time_only) is not bool):
        raise ValueError("invalid log candidate/window contract")
    scores: dict[str, dict[str, float]] = {arm: {} for arm in ARMS}
    support = {}
    if (not isinstance(panel, LogPanel) or panel.window != expected
            or panel.clock_policy not in ("receipt_bound", "event_time_only")
            or (panel.clock_policy != "receipt_bound" and not allow_event_time_only)):
        return dict(methods={arm: _decide({}) for arm in ARMS}, support={}, unavailable=True, receipt_valid=False)
    try:
        by_service = _validated_blocks(panel)
    except ValueError:
        return dict(methods={arm: _decide({}) for arm in ARMS}, support={}, unavailable=True, receipt_valid=False)
    expected_pre, expected_post = expected.block_counts
    for svc in roster:
        pre, post = by_service.get(svc, ([], []))
        if len(pre) < 3 or len(post) < 3:
            continue  # silence or sparse observation is not known healthy
        a, b = mean(r.total_lines for r in pre), mean(r.total_lines for r in post)
        scores["line_volume"][svc] = abs(b-a) / max(a, b)
        for arm, template in (("typed_lines", False), ("pooled_templates", True)):
            scores[arm][svc] = _lower_change([_pooled_bound(x, template) for x in pre],
                                            [_pooled_bound(x, template) for x in post])
        strata = defaultdict(lambda: [[], []])
        for phase, blocks in enumerate((pre, post)):
            for block in blocks:
                for key, state in block.template_states:
                    strata[key][phase].append(state)
        matched = weighted = raw = 0
        for ref, query in strata.values():
            if len(ref) < 3 or len(query) < 3:
                continue
            matched += 1
            lower = _lower_change([_bound(ref)], [_bound(query)])
            if query.count(1) < 2:
                continue
            raw = max(raw, lower)
            fraction = min(len(ref) / expected_pre, len(query) / expected_post)
            weighted = max(weighted, lower * fraction)
        if matched:
            scores["matched_template"][svc] = weighted
            scores["matched_unweighted"][svc] = raw
        support[svc] = dict(reference_blocks=len(pre), query_blocks=len(post), matched_templates=matched)
    return dict(methods={arm: _decide(values) for arm, values in scores.items()}, support=support,
                unavailable=not bool(scores["matched_template"]), receipt_valid=True, clock_policy=panel.clock_policy)
