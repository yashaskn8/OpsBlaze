"""Read-only coverage of retained, single-stream hourly shadow-audit reports."""

import argparse
import json
import sys
import time

from backend.evaluation.model_manifest import valid_digest
from backend.evaluation.shadow_ml import MAX_BATCH, read_json
from backend.evaluation.shadow_route_audit import WINDOW_SECONDS, signed_report_window
from backend.evaluation.shadow_window import completed_window

MAX_HOURS = 168
MAX_REPORTS = 1024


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
    parser.add_argument('--input', required=True, help='JSON array of reports from one trusted scoped stream')
    parser.add_argument('--start', required=True, type=int, help='UTC epoch seconds')
    parser.add_argument('--end', required=True, type=int, help='UTC epoch seconds')
    parser.add_argument('--pin', required=True)
    parser.add_argument('--generation', required=True, type=int)
    args = parser.parse_args()
    try:
        report = coverage(read_json(args.input), start=args.start, end=args.end, pin=args.pin,
                          generation=args.generation, now=int(time.time()))
        print(json.dumps(report, allow_nan=False))
    except (ValueError, OSError, TypeError, RecursionError):
        print('Retained shadow coverage unavailable.', file=sys.stderr)
        return 2
    return 1 if report['unobserved_ends'] or report['missing_scheduled_ends'] or report['duplicate_scheduled_ends'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
