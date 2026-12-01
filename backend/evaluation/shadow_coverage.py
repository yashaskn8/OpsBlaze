"""Read-only coverage of retained, single-stream hourly shadow-audit reports."""

import argparse
import json
import sys
import time
from pathlib import Path

from backend.evaluation.model_manifest import valid_digest
from backend.evaluation.shadow_ml import MAX_BATCH, read_json
from backend.evaluation.shadow_route_audit import WINDOW_SECONDS, signed_report_window
from backend.evaluation.shadow_window import completed_window

MAX_HOURS = 168
MAX_REPORTS = 1024
MAX_JOURNAL_ENTRIES = 4096
MAX_JOURNAL_LINE = 64 * 1024
MAX_JOURNAL_BYTES = 16 * 1024 * 1024
SHADOW_UNIT = 'opsblaze-shadow-audit.service'
AUDIT_FAILURE = 'Signed hourly shadow audit unavailable.'


def unique_json(raw):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate journal JSON key')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def read_journal(path, uid):
    """Read a bounded, already-authorized JSON-lines journal export.

    Journal metadata is checked for consistency, not authenticated here.
    The caller must ensure a single tenant/service stream and trusted provenance.
    """
    if type(uid) is not int or not 1 <= uid < 2**32 - 1:
        raise ValueError('invalid journal service UID')
    reports, cursors = [], set()
    total = 0
    with Path(path).open('rb') as stream:
        for _ in range(MAX_JOURNAL_ENTRIES + 1):
            line = stream.readline(MAX_JOURNAL_LINE + 1)
            if not line:
                return reports
            total += len(line)
            if len(line) > MAX_JOURNAL_LINE or total > MAX_JOURNAL_BYTES:
                raise ValueError('journal export exceeds size limit')
            entry = unique_json(line)
            if (not isinstance(entry, dict) or entry.get('_SYSTEMD_UNIT') != SHADOW_UNIT
                    or entry.get('_UID') != str(uid) or entry.get('_TRANSPORT') != 'stdout'):
                raise ValueError('unexpected journal stream')
            cursor = entry.get('__CURSOR')
            if (not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024 or cursor in cursors
                    or len(cursors) >= MAX_JOURNAL_ENTRIES):
                raise ValueError('invalid or repeated journal cursor')
            cursors.add(cursor)
            message = entry.get('MESSAGE')
            if message == AUDIT_FAILURE:
                continue  # A failed audit supplies no observation for the window.
            if not isinstance(message, str):
                raise ValueError('invalid journal message')
            report = unique_json(message)
            if not isinstance(report, dict) or len(reports) >= MAX_REPORTS:
                raise ValueError('invalid or excessive journal reports')
            reports.append(report)
    raise ValueError('journal export exceeds entry limit')


def coverage(reports, *, start, end, pin, generation, now):
    """Identify missing scheduled reports and separate explicit replay evidence.

    Input must come from one independently scoped, trusted retained report stream.
    This function cannot authenticate journal records or prove collector delivery.
    """
    _, settled_end = completed_window(now)
    if (type(start) is not int or type(end) is not int or start < 0
            or start % WINDOW_SECONDS or end % WINDOW_SECONDS
            or not 0 < end - start <= MAX_HOURS * WINDOW_SECONDS or end > settled_end
            or not valid_digest(pin) or type(generation) is not int or generation < 1
            or not isinstance(reports, list) or len(reports) > MAX_REPORTS):
        raise ValueError('invalid coverage scope')
    scheduled, replayed = {}, set()
    for report in reports:
        if (not isinstance(report, dict) or report.get('scope') != 'READ_ONLY_ROUTE_AUDIT'
                or report.get('promotion_eligible') is not False
                or report.get('artifact_sha256') != pin or report.get('model_generation') != generation):
            raise ValueError('invalid report identity')
        left, right = signed_report_window(report)
        samples = report.get('samples')
        if (not start <= left < right <= end or type(samples) is not int or not 0 <= samples <= MAX_BATCH
                or report.get('state') != ('OBSERVED' if samples else 'NO_DATA')
                or ('replay_requested' in report and report['replay_requested'] is not True)):
            raise ValueError('invalid retained report')
        if report.get('replay_requested') is True:
            replayed.add(right)
        else:
            scheduled[right] = scheduled.get(right, 0) + 1
    expected = range(start + WINDOW_SECONDS, end + 1, WINDOW_SECONDS)
    missing = [right for right in expected if right not in scheduled]
    return {'scope': 'RETAINED_REPORT_COVERAGE_ONLY', 'promotion_eligible': False,
            'window_start': start, 'window_end': end, 'expected_hours': (end - start) // WINDOW_SECONDS,
            'scheduled_hours': len(scheduled), 'missing_scheduled_ends': missing,
            'replayed_ends': sorted(replayed), 'unobserved_ends': [right for right in missing if right not in replayed],
            'duplicate_scheduled_ends': sorted(right for right, count in scheduled.items() if count > 1)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--input', help='JSON array of reports from one trusted scoped stream')
    source.add_argument('--journal-input', help='JSON-lines journal export from the shadow unit')
    parser.add_argument('--journal-uid', type=int, help='independently configured shadow service UID')
    parser.add_argument('--start', required=True, type=int, help='UTC epoch seconds')
    parser.add_argument('--end', required=True, type=int, help='UTC epoch seconds')
    parser.add_argument('--pin', required=True)
    parser.add_argument('--generation', required=True, type=int)
    args = parser.parse_args()
    if (args.journal_input is None) != (args.journal_uid is None):
        parser.error('--journal-input and --journal-uid must be supplied together')
    try:
        reports = (read_journal(args.journal_input, args.journal_uid) if args.journal_input is not None
                   else read_json(args.input))
        report = coverage(reports, start=args.start, end=args.end, pin=args.pin,
                          generation=args.generation, now=int(time.time()))
        print(json.dumps(report, allow_nan=False))
    except (ValueError, OSError, TypeError, RecursionError):
        print('Retained shadow coverage unavailable.', file=sys.stderr)
        return 2
    return 1 if report['unobserved_ends'] or report['missing_scheduled_ends'] or report['duplicate_scheduled_ends'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
