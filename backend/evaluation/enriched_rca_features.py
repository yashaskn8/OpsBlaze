"""Bounded, oracle-independent, OpenTelemetry-aligned causal feature extraction.

Extracts structured multi-modal evidence from raw logs and distributed traces
without encoding dataset names, service names, or benchmark labels:
1. Drain-style log template normalization (stripping timestamps, UUIDs, IPs,
   hex tokens, quoted values, bracketed lists, key=value payloads, and numbers).
2. Cross-service Inverse Document Frequency (IDF) separating service-local novel
   error/behavioral templates (df=1) from mesh-wide propagated exceptions (df>=3).
3. Distinction between remote/downstream client errors (HTTP 5xx client, RPC
   unavailable/timeout/refused) and local internal exceptions, plus template
   cardinality guards to prevent high-cardinality INFO logs from creating noise.
4. Request-level OpenTelemetry span attribution:
   - Leaf error localization (failing spans with zero failing direct children).
   - Span self-time calculation (span duration minus direct child durations) so
     callers waiting on slow callees are not blamed for downstream latency.
   - Per-operation structural novelty (new operations post-onset), operation-level
     self-time jumps, and weighted directed caller -> callee edge shifts.
   - Explicit missing-observation coverage indicators (e.g., blank statusCode).

Pure Python standard library only: zero optional runtime dependencies.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import islice
from statistics import median
from typing import Any

from backend.evaluation.causal_evidence_contract import valid_identifier
from backend.evaluation.observation_bounds import observed_rate_bounds
from backend.evaluation.observed_spans import (
    Span,
    SpanKey,
    SpanRow,
    observe_spans,
    overlap_us,
)

MAX_LOG_ROWS = 500_000
MAX_SPAN_ROWS = 500_000
MAX_TEMPLATES_PER_SERVICE = 4096
MAX_LOG_MESSAGE_CHARS = 65_536
MAX_LOG_TEXT_CHARS = 128_000_000
MAX_LOG_SERVICES = 10_000
LOG_TEMPLATE_PREFIX = 160

_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_CLF_TS_RE = re.compile(r"\d{2}/[A-Za-z]{3}/\d{4}:\d{2}:\d{2}:\d{2}\s+[+-]\d{4}")
_BRACKET_LIST_RE = re.compile(r"\[[^\]]{4,}\]")
_QUOTED_RE = re.compile(r"'[^']{2,}'|\"[^\"]{2,}\"")
_KV_VAL_RE = re.compile(r"(=)([A-Za-z0-9_.:/-]{4,})")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}\b")
_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_HEX_RE = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")

_ERROR_LOG_RE = re.compile(
    r"\b(error|exception|fail|failed|failure|fatal|panic|timeout|timed\s+out|"
    r"refused|unavailable|50[0-9]|nullpointer|traceback|crash|aborted|denied|invalid|corrupt)\b",
    re.IGNORECASE,
)
_REMOTE_CLIENT_ERR_RE = re.compile(
    r"(HttpServerErrorException|HttpClientErrorException|RestClientException|"
    r"StatusCode\.UNAVAILABLE|StatusCode\.DEADLINE_EXCEEDED|ResourceAccessException|"
    r"connection\s+refused|service\s+unavailable|bad\s+gateway|gateway\s+timeout|"
    r"upstream\s+.*(error|timeout|failed)|rpc\s+error|dial\s+tcp|eof\b|"
    r"\b50[234]\b|status[=:\s]+50[0234])",
    re.IGNORECASE,
)
# Preserve the original compiled comparator for source-equivalence tests;
# the expensive wildcard branch is evaluated by a cached linear scan.
_UPSTREAM_BRANCH = r"upstream\s+.*(error|timeout|failed)|"
_REMOTE_DIRECT_ERR_RE = re.compile(_REMOTE_CLIENT_ERR_RE.pattern.replace(_UPSTREAM_BRANCH, ""), re.IGNORECASE)
_UPSTREAM_PREFIX_RE = re.compile(r"upstream\s+", re.IGNORECASE)
_UPSTREAM_OUTCOME_RE = re.compile(r"error|timeout|failed", re.IGNORECASE)


def _remote_client_error(message: str) -> bool:
    if _REMOTE_DIRECT_ERR_RE.search(message):
        return True
    outcomes = _UPSTREAM_OUTCOME_RE.finditer(message)
    target = next(outcomes, None)
    if target is None:
        return False
    line_end = -1
    for upstream in _UPSTREAM_PREFIX_RE.finditer(message):
        end = upstream.end()
        while target is not None and target.start() < end:
            target = next(outcomes, None)
        if target is None:
            break
        # The original dot does not cross LF. Greedy initial whitespace
        # can contain LF; its end is the start of the wildcard region.
        if end >= line_end:
            newline = message.find("\n", end)
            line_end = len(message) if newline == -1 else newline
        if target.start() < line_end:
            return True
    return False


_LOCAL_INTERNAL_ERR_RE = re.compile(
    r"(NullPointerException|ZeroDivisionError|IndexOutOfBounds|ArrayIndexOutOfBounds|"
    r"IllegalArgumentException|IllegalStateException|ClassCastException|KeyError|"
    r"AttributeError|TypeError|ValueError|AssertionError|ArithmeticException|"
    r"RuntimeException|Segmentation|panic:|OutOfMemoryError|StackOverflowError|"
    r"NumberFormatException|NoSuchElementException|ParseException)",
    re.IGNORECASE,
)


_COMBINED_TOKEN_RE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?|\d{2}/[A-Za-z]{3}/\d{4}:\d{2}:\d{2}:\d{2}\s+[+-]\d{4})"
    r"|(?P<uuid>\b[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}\b)"
    r"|(?P<ip>\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b)"
    r"|(?P<brk>\[[^\]]{4,}\])"
    r"|(?P<quot>'[^']{2,}'|\"[^\"]{2,}\")"
    r"|(?P<kv>=[A-Za-z0-9_.:/-]{4,})"
    r"|(?P<hex>\b[0-9a-fA-F]{8,}\b)"
    r"|(?P<num>\b\d+(?:\.\d+)?\b)"
)
_BRACKET_BRANCH = r"|(?P<brk>\[[^\]]{4,}\])"
# Bracket scanning is linear even with many unclosed '[' characters. All
# other token families retain the original combined regex semantics.
_NONBRACKET_TOKEN_RE = re.compile(_COMBINED_TOKEN_RE.pattern.replace(_BRACKET_BRANCH, ""))
_TOKEN_REPL = {
    "ts": "<TS>",
    "uuid": "<UUID>",
    "ip": "<IP>",
    "brk": "[<L>]",
    "quot": "<Q>",
    "kv": "=<V>",
    "hex": "<HEX>",
    "num": "<N>",
}


def _repl_token(match: re.Match[str]) -> str:
    return _TOKEN_REPL[match.lastgroup or "num"]


def _next_bracket(text: str, pos: int) -> tuple[int, int] | None:
    """First historical bracket-list match, without repeated suffix searches."""
    while (left := text.find("[", pos)) != -1:
        right = text.find("]", left + 1)
        if right == -1:
            return None
        if right - left >= 5:  # original pattern: at least four interior chars
            return left, right + 1
        # Any later '[' before this same ']' has still fewer interior chars.
        pos = right + 1
    return None


def normalize_log_template(message: str | None) -> str:
    """Bound input work and preserve the historical first 160 normalized chars."""
    if message is None:
        return ""
    if not isinstance(message, str) or len(message) > MAX_LOG_MESSAGE_CHARS:
        raise ValueError("invalid or oversized log template text")
    stripped = message.strip()
    if not stripped:
        return ""
    nl = stripped.find("\n")
    text = stripped[:nl] if nl >= 0 else stripped
    pos = length = 0
    pieces: list[str] = []
    bracket = _next_bracket(text, pos)
    other = _NONBRACKET_TOKEN_RE.search(text, pos)
    while pos < len(text) and length < LOG_TEMPLATE_PREFIX:
        if bracket is None and other is None:
            pieces.append(text[pos:pos + LOG_TEMPLATE_PREFIX - length])
            break
        # A bracket-list token always begins with '['; the other families
        # cannot begin at that character. Leftmost match order is unchanged.
        if bracket is not None and (other is None or bracket[0] < other.start()):
            start, end = bracket
            replacement = _TOKEN_REPL["brk"]
        else:
            start, end = other.span()
            replacement = _repl_token(other)
        literal = text[pos:min(start, pos + LOG_TEMPLATE_PREFIX - length)]
        pieces.append(literal)
        length += len(literal)
        if length == LOG_TEMPLATE_PREFIX:
            break
        replacement = replacement[:LOG_TEMPLATE_PREFIX - length]
        pieces.append(replacement)
        length += len(replacement)
        pos = end
        if length == LOG_TEMPLATE_PREFIX:
            break
        # A cached match outside the consumed token remains valid. An
        # overlapping discarded match must be re-searched from the new pos.
        if bracket is not None and bracket[0] < pos:
            bracket = _next_bracket(text, pos)
        if other is not None and other.start() < pos:
            other = _NONBRACKET_TOKEN_RE.search(text, pos)
    return "".join(pieces)


def _count_template(counter: Counter[str], template: str) -> bool:
    if len(counter) >= MAX_TEMPLATES_PER_SERVICE and template not in counter:
        return False
    counter[template] += 1
    return True


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo))


def _span_is_error(status_code: Any) -> bool | None:
    """Historical untyped status interpretation for archived replay only.

    Bare 0..16 and textual UNSET retain the old comparator's conventions.
    They do not identify a status namespace and cannot establish an observed
    OTel success or failure. Use extract_observed_trace_features for current
    evidence: its typed/explicit status admission leaves these ambiguous.
    """
    if status_code is None or status_code == "" or type(status_code) is bool:
        return None
    try:
        numeric = float(status_code)
    except (TypeError, ValueError, OverflowError):
        if not isinstance(status_code, str):
            return None
        s = status_code.strip().upper()
        if s in ("ERROR", "ERR", "FAIL", "FAILED"):
            return True
        if s in ("OK", "UNSET", "SUCCESS"):
            return False
        return None
    # Legacy integral CSV encodings stay replayable, but invalid fractional
    # or nonfinite values must never be silently truncated into known outcomes.
    if not math.isfinite(numeric) or not numeric.is_integer():
        return None
    code = int(numeric)
    if code == 0 or 200 <= code <= 299:
        return False
    if 1 <= code <= 16 or 400 <= code <= 599:
        return True
    return None


def extract_enriched_log_features(
    rows: Iterable[tuple[float, str, str]],
    *,
    inject_time: float,
    candidate_services: set[str] | None = None,
    max_rows: int = MAX_LOG_ROWS,
) -> dict[str, dict[str, Any]]:
    """Extract per-service Drain-normalized log features and cross-service IDF scores.

    ``rows`` yields ``(timestamp_seconds, service_name, message)``.
    """
    if (type(max_rows) is not int or not 1 <= max_rows <= MAX_LOG_ROWS
            or type(inject_time) not in (int, float) or not -253402300799 <= inject_time <= 253402300799
            or not math.isfinite(inject_time)):
        raise ValueError("invalid log observation boundary or row budget")
    if candidate_services is not None and (
        not isinstance(candidate_services, (set, frozenset)) or len(candidate_services) > MAX_LOG_SERVICES
        or not all(valid_identifier(s, 512) for s in candidate_services)
    ):
        raise ValueError("invalid log candidate roster")
    pre_all: dict[str, Counter[str]] = defaultdict(Counter)
    post_all: dict[str, Counter[str]] = defaultdict(Counter)
    pre_err: dict[str, Counter[str]] = defaultdict(Counter)
    post_err: dict[str, Counter[str]] = defaultdict(Counter)
    pre_tot: Counter[str] = Counter()
    post_tot: Counter[str] = Counter()
    pre_err_tot: Counter[str] = Counter()
    post_err_tot: Counter[str] = Counter()
    post_remote_err: Counter[str] = Counter()
    pre_remote_err: Counter[str] = Counter()
    post_local_err: Counter[str] = Counter()
    pre_local_err: Counter[str] = Counter()
    first_post_tmpl_ts: dict[tuple[str, str], float] = {}
    first_post_err_tmpl_ts: dict[tuple[str, str], float] = {}
    pre_all_incomplete: set[str] = set()
    post_all_incomplete: set[str] = set()
    pre_err_incomplete: set[str] = set()
    post_err_incomplete: set[str] = set()
    services: set[str] = set()
    incomplete_text: set[str] = set()
    # An explicit built-in collection can establish its supplied length
    # without probing beyond budget; a generic iterator cannot.
    known_size = len(rows) if type(rows) in (list, tuple) else None
    scanned = text_chars = 0
    pre_min_ts = math.inf
    pre_max_ts = -math.inf
    post_min_ts = math.inf
    post_max_ts = -math.inf

    if known_size is not None and known_size > max_rows:
        raise ValueError("log row budget exceeded")
    for row in islice(rows, max_rows):
        scanned += 1
        if not isinstance(row, (tuple, list)) or len(row) != 3:
            raise ValueError("invalid log observation row")
        ts_sec, svc, msg = row
        if not valid_identifier(svc, 512):
            raise ValueError("invalid log observation entity")
        if candidate_services is not None and svc not in candidate_services:
            continue
        if (type(ts_sec) not in (int, float) or not -253402300799 <= ts_sec <= 253402300799
                or not math.isfinite(ts_sec) or (msg is not None and not isinstance(msg, str))):
            raise ValueError("invalid log observation timestamp or text")
        raw_msg = msg or ""
        text_chars += len(raw_msg)
        if len(raw_msg) > MAX_LOG_MESSAGE_CHARS or text_chars > MAX_LOG_TEXT_CHARS:
            raise ValueError("log observation text budget exceeded")
        services.add(svc)
        if len(services) > MAX_LOG_SERVICES:
            raise ValueError("log observation service budget exceeded")
        tmpl = normalize_log_template(raw_msg)
        is_err = bool(_ERROR_LOG_RE.search(raw_msg))
        is_remote = is_err and _remote_client_error(raw_msg)
        is_local = is_err and bool(_LOCAL_INTERNAL_ERR_RE.search(raw_msg)) and not is_remote
        if not tmpl:
            incomplete_text.add(svc)

        if ts_sec < inject_time:
            pre_min_ts = min(pre_min_ts, ts_sec)
            pre_max_ts = max(pre_max_ts, ts_sec)
            pre_tot[svc] += 1
            if tmpl and not _count_template(pre_all[svc], tmpl):
                pre_all_incomplete.add(svc)
            if is_err:
                pre_err_tot[svc] += 1
                if not _count_template(pre_err[svc], tmpl):
                    pre_err_incomplete.add(svc)
                if is_remote:
                    pre_remote_err[svc] += 1
                if is_local:
                    pre_local_err[svc] += 1
        else:
            post_min_ts = min(post_min_ts, ts_sec)
            post_max_ts = max(post_max_ts, ts_sec)
            post_tot[svc] += 1
            key = (svc, tmpl)
            if tmpl and _count_template(post_all[svc], tmpl):
                first_post_tmpl_ts[key] = min(first_post_tmpl_ts.get(key, math.inf), ts_sec)
            elif tmpl:
                post_all_incomplete.add(svc)
            if is_err:
                post_err_tot[svc] += 1
                if _count_template(post_err[svc], tmpl):
                    # The earliest occurrence of the same structural template
                    # can be benign; it is not the onset of this error witness.
                    first_post_err_tmpl_ts[key] = min(first_post_err_tmpl_ts.get(key, math.inf), ts_sec)
                else:
                    post_err_incomplete.add(svc)
                if is_remote:
                    post_remote_err[svc] += 1
                if is_local:
                    post_local_err[svc] += 1

    # A full prefix cannot establish the remainder of a one-pass iterator.
    # Never derive counts, crash-like silence, or novelty from that prefix.
    if scanned == max_rows and known_size != scanned:
        raise ValueError("log row budget reached; observation completeness unknown")
    if known_size is not None and (known_size != scanned or len(rows) != scanned):
        raise ValueError("source log collection changed during extraction")
    # A supplied collection may be complete as an iterable without proving
    # per-service phase collection enrollment. A missing phase is not a
    # measured zero-event normal phase and cannot certify traffic collapse.
    all_svcs = sorted(set(pre_tot) | set(post_tot))
    phase_incomplete = {s for s in all_svcs if not pre_tot[s] or not post_tot[s]}
    if candidate_services is not None:
        # A named candidate with no records on either side is also unknown.
        # Count it in possible peer occurrences without fabricating a row.
        phase_incomplete.update(candidate_services.difference(all_svcs))
    err_incomplete = pre_err_incomplete | post_err_incomplete | incomplete_text | phase_incomplete
    behav_incomplete = (pre_all_incomplete | post_all_incomplete | post_err_incomplete
                        | incomplete_text | phase_incomplete)

    pre_span_s = max(1.0, (pre_max_ts - pre_min_ts) if math.isfinite(pre_min_ts) else 1.0)
    post_span_s = max(1.0, (post_max_ts - post_min_ts) if math.isfinite(post_min_ts) else 1.0)
    rate_scale = pre_span_s / post_span_s

    if not all_svcs:
        return {}

    # Cross-service document frequency (df) of novel and surging templates
    novel_err_df: Counter[str] = Counter()
    novel_behav_df: Counter[str] = Counter()
    surge_err_df: Counter[str] = Counter()

    for svc in all_svcs:
        if svc not in err_incomplete:
            for t, c in post_err[svc].items():
                pre_c = pre_err[svc][t]
                if pre_c == 0 and c >= 2:
                    novel_err_df[t] += 1
                elif pre_c > 0 and c >= 3 and (c * rate_scale) >= 2.5 * pre_c:
                    surge_err_df[t] += 1
        if svc not in behav_incomplete:
            for t, c in post_all[svc].items():
                if t in post_err[svc]:
                    continue
                if pre_all[svc][t] == 0 and c >= 2:
                    novel_behav_df[t] += 1

    out: dict[str, dict[str, Any]] = {}
    for svc in all_svcs:
        p_tot = pre_tot[svc]
        q_tot = post_tot[svc]
        p_err = pre_err_tot[svc]
        q_err = post_err_tot[svc]
        pre_rate = p_tot / pre_span_s
        post_rate = q_tot / post_span_s
        drop_ratio = ((pre_rate - post_rate) / pre_rate
                      if pre_rate > 0 and svc not in phase_incomplete else 0.0)
        # Counts of observed positive lexical errors remain descriptive; a
        # missing message body cannot prove an absent baseline error.
        err_surge_ratio = (((q_err / post_span_s) / max(1.0 / pre_span_s, p_err / pre_span_s))
                           if q_err > 0 and svc not in incomplete_text and svc not in phase_incomplete else 0.0)

        # Pre-onset template cardinality ratio guards against high-cardinality dynamic INFO logs
        pre_card_ratio = len(pre_all[svc]) / max(1, p_tot) if p_tot >= 20 else 0.0
        behav_reliability = 1.0 if pre_card_ratio <= 0.08 else (0.35 if pre_card_ratio <= 0.20 else 0.05)

        nov_err_idf = 0.0
        nov_err_cnt = 0
        nov_err_uniq_cnt = 0
        nov_err_uniq_events = 0
        earliest_err_onset: float | None = None
        error_templates = post_err[svc] if svc not in err_incomplete else {}
        behavior_templates = post_all[svc] if svc not in behav_incomplete else {}
        for t, c in error_templates.items():
            if pre_err[svc][t] == 0 and c >= 2:
                df = max(1, novel_err_df[t] + len(err_incomplete))
                nov_err_idf += math.log1p(c) / (df ** 2)
                nov_err_cnt += 1
                if df == 1:
                    nov_err_uniq_cnt += 1
                    nov_err_uniq_events += c
                ts0 = first_post_err_tmpl_ts.get((svc, t))
                if ts0 is not None:
                    onset_s = max(0.0, ts0 - inject_time)
                    earliest_err_onset = onset_s if earliest_err_onset is None else min(earliest_err_onset, onset_s)

        surge_err_idf = 0.0
        for t, c in error_templates.items():
            pre_c = pre_err[svc][t]
            if pre_c > 0 and c >= 3 and (c * rate_scale) >= 2.5 * pre_c:
                df = max(1, surge_err_df[t] + len(err_incomplete))
                ratio = (c * rate_scale) / pre_c
                surge_err_idf += math.log1p(ratio) / (df ** 2)
                ts0 = first_post_err_tmpl_ts.get((svc, t))
                if ts0 is not None:
                    onset_s = max(0.0, ts0 - inject_time)
                    earliest_err_onset = onset_s if earliest_err_onset is None else min(earliest_err_onset, onset_s)

        nov_behav_idf = 0.0
        nov_behav_uniq_cnt = 0
        nov_behav_uniq_events = 0
        earliest_behav_onset: float | None = None
        for t, c in behavior_templates.items():
            if t in post_err[svc]:
                continue
            if pre_all[svc][t] == 0 and c >= 2:
                df = max(1, novel_behav_df[t] + len(behav_incomplete))
                nov_behav_idf += (math.log1p(c) / (df ** 2)) * behav_reliability
                if df == 1:
                    nov_behav_uniq_cnt += 1
                    nov_behav_uniq_events += c
                ts0 = first_post_tmpl_ts.get((svc, t))
                if ts0 is not None:
                    onset_s = max(0.0, ts0 - inject_time)
                    earliest_behav_onset = onset_s if earliest_behav_onset is None else min(earliest_behav_onset, onset_s)

        if svc in incomplete_text or svc in phase_incomplete:
            # Unreadable or missing-phase records may conceal either class
            # of baseline error.
            # Do not synthesize typed-origin/caller deltas from unknown text.
            remote_err_delta = local_err_delta = 0
        else:
            remote_err_delta = max(0, post_remote_err[svc] - round(pre_remote_err[svc] / rate_scale))
            local_err_delta = max(0, post_local_err[svc] - round(pre_local_err[svc] / rate_scale))

        out[svc] = {
            **({"error_template_evidence_incomplete": svc in err_incomplete,
                "behavior_template_evidence_incomplete": svc in behav_incomplete,
                "log_content_incomplete": svc in incomplete_text,
                "reference_log_observation_missing": p_tot == 0,
                "query_log_observation_missing": q_tot == 0,
                "unknown_error_template_peers": len(err_incomplete) - int(svc in err_incomplete),
                "unknown_behavior_template_peers": len(behav_incomplete) - int(svc in behav_incomplete)}
               if err_incomplete or behav_incomplete else {}),
            "pre_logs": p_tot,
            "post_logs": q_tot,
            "pre_errors": p_err,
            "post_errors": q_err,
            "err_surge_ratio": round(err_surge_ratio, 4),
            "log_drop_ratio": round(drop_ratio, 4),
            "anomalous_error_surge": bool(q_err >= 3 and err_surge_ratio >= 2.5),
            "anomalous_traffic_drop": bool(p_tot >= 20 and drop_ratio >= 0.65),
            "pre_template_cardinality_ratio": round(pre_card_ratio, 4),
            "novel_err_templates_count": nov_err_cnt,
            "novel_err_unique_count": nov_err_uniq_cnt,
            "novel_err_unique_events": nov_err_uniq_events,
            "novel_err_idf_score": round(nov_err_idf, 4),
            "err_template_surge_idf_score": round(surge_err_idf, 4),
            "novel_behav_unique_count": nov_behav_uniq_cnt,
            "novel_behav_unique_events": nov_behav_uniq_events,
            "novel_behav_idf_score": round(nov_behav_idf, 4),
            "remote_client_err_delta": remote_err_delta,
            "local_internal_err_delta": local_err_delta,
            "first_novel_err_onset_s": round(earliest_err_onset, 2) if earliest_err_onset is not None else None,
            "first_novel_behav_onset_s": round(earliest_behav_onset, 2) if earliest_behav_onset is not None else None,
        }
    return out


def extract_enriched_trace_features(
    rows: Iterable[tuple[str, str, str | None, str, str, float, float, Any]],
    *,
    inject_time: float,
    candidate_services: set[str] | None = None,
    max_rows: int = MAX_SPAN_ROWS,
) -> dict[str, Any]:
    """Historical request-level span comparator (not source-typed status proof).

    ``rows`` yields ``(trace_id, span_id, parent_span_id, service_name,
    operation_name, start_time_seconds, duration_us, status_code)``.
    """
    if (type(inject_time) not in (int, float) or not -253402300799 <= inject_time <= 253402300799
            or type(max_rows) is not int or not 1 <= max_rows <= MAX_SPAN_ROWS):
        raise ValueError("invalid historical trace boundary or row budget")
    return _trace_features(rows, inject_time, candidate_services, max_rows, observed=False)


def extract_observed_trace_features(
    rows: Iterable[SpanRow], *, inject_time: float,
    candidate_services: set[str] | None = None, max_rows: int = MAX_SPAN_ROWS,
) -> dict[str, Any]:
    """Score measured spans only. Exclusive latency is conditional on observed children."""
    if type(inject_time) not in (float, int) or not -253402300799 <= inject_time <= 253402300799:
        raise ValueError("invalid trace boundary")
    return _trace_features(rows, inject_time, candidate_services, max_rows, observed=True)


def _legacy_spans(
    rows: Iterable[SpanRow], max_rows: int,
) -> tuple[dict[SpanKey, Span], int, int]:
    # Store compact per-span records indexed by (trace_id, span_id)
    # tuple: (service, parent_id, operation, start_s, dur_us, is_err)
    spans: dict[tuple[str, str], tuple[str, str | None, str, float, float, bool | None]] = {}

    total_rows = 0
    non_null_status = 0
    known_size = len(rows) if type(rows) in (list, tuple) else None
    if known_size is not None and known_size > max_rows:
        raise ValueError("historical span row budget exceeded")
    scanned = 0
    for tid, sid, pid, svc, op, start_s, dur_us, status in islice(rows, max_rows):
        scanned += 1
        if not tid or not sid or not svc:
            continue
        if not math.isfinite(start_s):
            continue
        d_us = float(dur_us) if (dur_us is not None and math.isfinite(float(dur_us)) and float(dur_us) >= 0.0) else 0.0
        is_err = _span_is_error(status)
        total_rows += 1
        if is_err is not None:
            non_null_status += 1
        pid_clean = str(pid).strip() if pid else None
        if pid_clean == sid:
            pid_clean = None
        spans[(tid, sid)] = (svc, pid_clean, str(op or ""), start_s, d_us, is_err)

    if scanned == max_rows and known_size != scanned:
        raise ValueError("historical span row budget reached; observation completeness unknown")
    if known_size is not None and (known_size != scanned or len(rows) != scanned):
        raise ValueError("historical span collection changed during extraction")
    return spans, total_rows, non_null_status


def _trace_features(
    rows: Iterable[SpanRow], inject_time: float, candidate_services: set[str] | None,
    max_rows: int, *, observed: bool,
) -> dict[str, Any]:
    counters: dict[str, int] = {}
    if observed:
        data = observe_spans(rows, max_rows=max_rows)
        if data.counts["row_budget_reached"]:
            # A bounded prefix is diagnostic input accounting, not a complete
            # two-phase observation. Preserve raw receipts but never expose
            # partial traffic/error/latency or topology as scoreable evidence.
            return {"observation_counts": data.counts, "status_code_coverage": 0.0,
                    "edges": [], "edges_v2": [], "service_stats": {}, "total_spans_processed": 0,
                    "comparison_unavailable_reason": "row_budget_reached"}
        spans = data.spans
        children_dur_sum = data.child_wall_us
        parent_has_failing_child = data.overlapping_failed_child
        total_rows = non_null_status = 0
        for svc, _, _, _, _, is_err in spans.values():
            if candidate_services is None or svc in candidate_services:
                total_rows += 1
                non_null_status += is_err is not None
        counters = data.counts
    else:
        spans, total_rows, non_null_status = _legacy_spans(rows, max_rows)
        children_dur_sum = defaultdict(float)
        parent_has_failing_child = set()

    if not spans:
        return {**({"observation_counts": counters} if observed else {}), "status_code_coverage": 0.0, "edges": [], "edges_v2": [], "service_stats": {}}

    # Pass 2: link parent-child spans within the exact same traceID
    edge_counts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0, 0])  # pre_n, post_n, pre_err, post_err
    edge_durs: dict[tuple[str, str], tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    linked_edges: set[tuple[str, str]] = set()
    for (tid, sid), (svc, pid, _op, start_s, d_us, is_err) in spans.items():
        if not pid:
            continue
        pkey = (tid, pid)
        parent = spans.get(pkey)
        if parent is None:
            continue
        if not observed:
            children_dur_sum[pkey] += d_us
            if is_err is True:
                parent_has_failing_child.add(pkey)
        caller = parent[0]
        if (
            (caller != svc)
            and (candidate_services is None or (caller in candidate_services and svc in candidate_services))
        ):
            linked_edges.add((caller, svc))
            if observed:
                # Parentage is topology even for asynchronous/skewed clocks.
                # Such a link alone is not evidence of blocked caller latency.
                left, right = overlap_us(parent, start_s, d_us)
                if right <= left:
                    continue
                d_us = right - left
            ec = edge_counts[(caller, svc)]
            if start_s < inject_time:
                ec[0] += 1
                if is_err is True:
                    ec[2] += 1
                edge_durs[(caller, svc)][0].append(d_us)
            else:
                ec[1] += 1
                if is_err is True:
                    ec[3] += 1
                edge_durs[(caller, svc)][1].append(d_us)

    # Pass 3: aggregate per-service and per-operation request-level evidence
    pre_spans: Counter[str] = Counter()
    post_spans: Counter[str] = Counter()
    # Exact phase-local known outcome denominators are available only for the
    # stricter observed-span comparator, without changing legacy replay fields.
    pre_known: Counter[str] = Counter()
    post_known: Counter[str] = Counter()
    pre_errs: Counter[str] = Counter()
    post_errs: Counter[str] = Counter()
    local_leaf_pre_errs: Counter[str] = Counter()
    local_leaf_post_errs: Counter[str] = Counter()
    propagated_post_errs: Counter[str] = Counter()
    pre_tot_durs: dict[str, list[float]] = defaultdict(list)
    post_tot_durs: dict[str, list[float]] = defaultdict(list)
    pre_self_durs: dict[str, list[float]] = defaultdict(list)
    post_self_durs: dict[str, list[float]] = defaultdict(list)
    pre_op_cnt: dict[str, Counter[str]] = defaultdict(Counter)
    post_op_cnt: dict[str, Counter[str]] = defaultdict(Counter)
    pre_op_err: dict[str, Counter[str]] = defaultdict(Counter)
    post_op_err: dict[str, Counter[str]] = defaultdict(Counter)
    pre_op_known: dict[str, Counter[str]] = defaultdict(Counter)
    post_op_known: dict[str, Counter[str]] = defaultdict(Counter)
    pre_op_self: dict[tuple[str, str], list[float]] = defaultdict(list)
    post_op_self: dict[tuple[str, str], list[float]] = defaultdict(list)
    pre_op_total: dict[tuple[str, str], list[float]] = defaultdict(list)
    post_op_total: dict[tuple[str, str], list[float]] = defaultdict(list)
    first_post_op_ts: dict[tuple[str, str], float] = {}
    first_leaf_err_ts: dict[str, float] = {}

    for key, (svc, _pid, op, start_s, d_us, is_err) in spans.items():
        if candidate_services is not None and svc not in candidate_services:
            continue
        self_us = max(0.0, d_us - children_dur_sum.get(key, 0.0))
        has_bad_child = key in parent_has_failing_child
        if start_s < inject_time:
            pre_spans[svc] += 1
            if observed and is_err is not None:
                pre_known[svc] += 1
            pre_tot_durs[svc].append(d_us)
            pre_self_durs[svc].append(self_us)
            if op:
                pre_op_cnt[svc][op] += 1
                if observed and is_err is not None:
                    pre_op_known[svc][op] += 1
                if observed:
                    pre_op_total[(svc, op)].append(d_us)
                pre_op_self[(svc, op)].append(self_us)
            if is_err is True:
                pre_errs[svc] += 1
                if op:
                    pre_op_err[svc][op] += 1
                if not has_bad_child:
                    local_leaf_pre_errs[svc] += 1
        else:
            post_spans[svc] += 1
            if observed and is_err is not None:
                post_known[svc] += 1
            post_tot_durs[svc].append(d_us)
            post_self_durs[svc].append(self_us)
            if op:
                post_op_cnt[svc][op] += 1
                if observed and is_err is not None:
                    post_op_known[svc][op] += 1
                if observed:
                    post_op_total[(svc, op)].append(d_us)
                post_op_self[(svc, op)].append(self_us)
                ok = (svc, op)
                if ok not in first_post_op_ts or start_s < first_post_op_ts[ok]:
                    first_post_op_ts[ok] = start_s
            if is_err is True:
                post_errs[svc] += 1
                if op:
                    post_op_err[svc][op] += 1
                if has_bad_child:
                    propagated_post_errs[svc] += 1
                else:
                    local_leaf_post_errs[svc] += 1
                    if svc not in first_leaf_err_ts or start_s < first_leaf_err_ts[svc]:
                        first_leaf_err_ts[svc] = start_s

    all_svcs = sorted(set(pre_spans) | set(post_spans))
    # Cross-service df for novel operations (pre==0, post>=2)
    nov_op_df: Counter[str] = Counter()
    for svc in all_svcs:
        for op, cnt in post_op_cnt[svc].items():
            if pre_op_cnt[svc][op] == 0 and cnt >= 2:
                nov_op_df[op] += 1

    service_stats: dict[str, dict[str, Any]] = {}
    for svc in all_svcs:
        pre_td = sorted(pre_tot_durs[svc])
        post_td = sorted(post_tot_durs[svc])
        pre_sd = sorted(pre_self_durs[svc])
        post_sd = sorted(post_self_durs[svc])

        nov_ops_cnt = 0
        nov_ops_events = 0
        nov_ops_idf = 0.0
        earliest_op_onset: float | None = None
        for op, cnt in post_op_cnt[svc].items():
            if pre_op_cnt[svc][op] == 0 and cnt >= 2:
                df = max(1, nov_op_df[op])
                nov_ops_cnt += 1
                nov_ops_events += cnt
                nov_ops_idf += math.log1p(cnt) / (df ** 2)
                ts0 = first_post_op_ts.get((svc, op))
                if ts0 is not None:
                    onset_s = max(0.0, ts0 - inject_time)
                    earliest_op_onset = onset_s if earliest_op_onset is None else min(earliest_op_onset, onset_s)

        max_op_self_ratio = 1.0
        max_op_err_delta = 0.0
        max_op_err_delta_lower_bound = 0.0
        matched_op_status_bounds = 0
        matched_op_duration_comparisons = 0
        max_matched_op_duration_ratio = 1.0
        for op in set(pre_op_cnt[svc]) & set(post_op_cnt[svc]):
            pn = pre_op_cnt[svc][op]
            qn = post_op_cnt[svc][op]
            if min(pn, qn) < 5:
                continue
            pre_m = median(pre_op_self[(svc, op)]) if pre_op_self[(svc, op)] else 0.0
            post_m = median(post_op_self[(svc, op)]) if post_op_self[(svc, op)] else 0.0
            if pre_m >= 500.0 and post_m > pre_m + 2000.0:
                max_op_self_ratio = max(max_op_self_ratio, post_m / pre_m)
            pre_er = pre_op_err[svc][op] / pn
            post_er = post_op_err[svc][op] / qn
            if post_op_err[svc][op] >= 3 and post_er > pre_er:
                max_op_err_delta = max(max_op_err_delta, post_er - pre_er)
            if observed:
                # Compare like operations; service-wide pooled percentiles can
                # jump purely because the request mix changes. Inclusive span
                # latency does not prove local CPU or exclusive causal time.
                pre_total_med = median(pre_op_total[(svc, op)])
                post_total_med = median(post_op_total[(svc, op)])
                if pre_total_med >= 500.0:
                    matched_op_duration_comparisons += 1
                    if post_total_med > pre_total_med + 2000.0:
                        max_matched_op_duration_ratio = max(
                            max_matched_op_duration_ratio, post_total_med / pre_total_med
                        )
                pre_bounds = observed_rate_bounds(pre_op_err[svc][op], pre_op_known[svc][op], pn)
                post_bounds = observed_rate_bounds(post_op_err[svc][op], post_op_known[svc][op], qn)
                if pre_bounds is not None and post_bounds is not None:
                    matched_op_status_bounds += 1
                    if post_op_err[svc][op] >= 3:
                        max_op_err_delta_lower_bound = max(max_op_err_delta_lower_bound, post_bounds[0] - pre_bounds[1])

        p_s = pre_spans[svc]
        q_s = post_spans[svc]
        span_drop = (p_s - q_s) / p_s if p_s > 0 else 0.0
        service_stats[svc] = {
            "pre_spans": p_s,
            "post_spans": q_s,
            **({"pre_known_statuses": pre_known[svc], "post_known_statuses": post_known[svc]} if observed else {}),
            "span_drop_ratio": round(span_drop, 4),
            "pre_errors": pre_errs[svc],
            "post_errors": post_errs[svc],
            "local_leaf_pre_errors": local_leaf_pre_errs[svc],
            "local_leaf_post_errors": local_leaf_post_errs[svc],
            "propagated_post_errors": propagated_post_errs[svc],
            "pre_p90_us": round(_quantile(pre_td, 0.90), 2),
            "post_p90_us": round(_quantile(post_td, 0.90), 2),
            "pre_self_med_us": round(_quantile(pre_sd, 0.50), 2),
            "post_self_med_us": round(_quantile(post_sd, 0.50), 2),
            "pre_self_p90_us": round(_quantile(pre_sd, 0.90), 2),
            "post_self_p90_us": round(_quantile(post_sd, 0.90), 2),
            "novel_ops_count": nov_ops_cnt,
            "novel_ops_events": nov_ops_events,
            "novel_ops_idf_score": round(nov_ops_idf, 4),
            "max_op_self_lat_ratio": round(max_op_self_ratio, 4),
            # Historical numeric comparator retained, plus the deterministic
            # missing-outcome bound for explicitly qualified future scoring.
            "max_op_err_delta": round(max_op_err_delta, 4),
            **({"max_op_err_delta_lower_bound": max_op_err_delta_lower_bound,
                "matched_op_status_bounds": matched_op_status_bounds,
                "matched_op_duration_comparisons": matched_op_duration_comparisons,
                "max_matched_op_duration_ratio": max_matched_op_duration_ratio} if observed else {}),
            "first_leaf_err_onset_s": (
                round(max(0.0, first_leaf_err_ts[svc] - inject_time), 2)
                if svc in first_leaf_err_ts
                else None
            ),
            "first_novel_op_onset_s": round(earliest_op_onset, 2) if earliest_op_onset is not None else None,
        }

    edges_v2 = []
    for (caller, callee), (pn, qn, pe, qe) in sorted(edge_counts.items()):
        pre_d, post_d = edge_durs[(caller, callee)]
        lat_ratio = (
            round(median(post_d) / max(1.0, median(pre_d)), 4)
            if len(pre_d) >= 5 and len(post_d) >= 5 and median(pre_d) >= 500.0
            else 1.0
        )
        edges_v2.append({
            "caller": caller,
            "callee": callee,
            "pre_calls": pn,
            "post_calls": qn,
            "pre_err_calls": pe,
            "post_err_calls": qe,
            "call_drop_ratio": round((pn - qn) / pn, 4) if pn > 0 else 0.0,
            "lat_ratio": lat_ratio,
        })

    return {
        "status_code_coverage": round(non_null_status / max(1, total_rows), 4),
        "total_spans_processed": total_rows,
        **({"observation_counts": counters} if observed else {}),
        "edges": [[caller, callee] for caller, callee in sorted(linked_edges)],
        "edges_v2": edges_v2,
        "service_stats": service_stats,
    }
