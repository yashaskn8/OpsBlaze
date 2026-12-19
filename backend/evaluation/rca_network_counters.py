"""Project typed packet counters and score incident-local loss against traffic."""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation
from itertools import pairwise

from backend.evaluation.telemetry_benchmark import MAX_SAMPLES

COUNTER = re.compile(
    r"^(?P<service>.+?)[_-](?:container_)?network_"
    r"(?P<direction>receive|transmit)_(?P<measure>packets|packets_dropped)_total$"
)
DIRECTIONS = {"receive", "transmit"}
MAX_COUNTER = 2 ** 53
MAX_COLUMNS = 4096
DECIMAL_COUNTER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _integer(cell):
    # Check integrality in the CSV's decimal representation, before rounding.
    token = cell.strip()
    if len(token) > 64 or DECIMAL_COUNTER.fullmatch(token) is None:
        return None
    try:
        number = Decimal(token)
        if 0 <= number < MAX_COUNTER and number == number.to_integral_value():
            return int(number)
    except InvalidOperation:
        # Even a short exponent lexeme can exceed the Decimal exponent range.
        return None
    return None


def project_counters(raw, services, start, end):
    """Emit only paired, service-bound counters in the blind observation window."""
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    header = next(reader, [])
    services = set(services)
    if not header or len(header) > MAX_COLUMNS or header.count("time") != 1:
        return {"pairs": []}
    time_col = header.index("time")
    known = {}
    for i, column in enumerate(header):
        match = COUNTER.fullmatch(column)
        if match and match["service"] in services:
            key = (match["service"], match["direction"], match["measure"])
            known[key] = None if key in known else i

    pairs = []
    for service in sorted(services):
        for direction in sorted(DIRECTIONS):
            packets = known.get((service, direction, "packets"))
            drops = known.get((service, direction, "packets_dropped"))
            if packets is not None and drops is not None:
                pairs.append((packets, drops, {"service": service, "direction": direction, "samples": []}))

    seen = set()
    for index, row in enumerate(reader):
        if index >= MAX_SAMPLES or len(row) != len(header):
            return {"pairs": []}
        stamp = _integer(row[time_col])
        if stamp is None or not start <= stamp <= end:
            continue
        if stamp in seen:
            return {"pairs": []}
        seen.add(stamp)
        for packet_idx, drop_idx, pair in pairs:
            packets, drops = _integer(row[packet_idx]), _integer(row[drop_idx])
            if packets is not None and drops is not None:
                pair["samples"].append([stamp, packets, drops])
    for _, _, pair in pairs:
        pair["samples"].sort()
    return {"pairs": [pair for _, _, pair in pairs]}


def network_evidence(view, services, *, onset, start, end):
    """Use paired loss fractions, not absolute volume or isolated counter jumps."""
    services = set(services)
    pairs = view.get("pairs") if isinstance(view, dict) else None
    if not isinstance(pairs, list) or len(pairs) > 2 * len(services):
        raise ValueError("invalid packet-counter view")
    usable = 0
    supported = set()
    seen = set()
    for pair in pairs:
        if not isinstance(pair, dict):
            raise ValueError("invalid packet-counter pair")
        service, direction, rows = (pair.get(k) for k in ("service", "direction", "samples"))
        if (not isinstance(service, str) or service not in services or not isinstance(direction, str)
                or direction not in DIRECTIONS or (service, direction) in seen
                or not isinstance(rows, list) or len(rows) > MAX_SAMPLES):
            raise ValueError("invalid packet-counter pair")
        seen.add((service, direction))
        if any(not isinstance(row, list) or len(row) != 3
               or any(type(value) is not int or not 0 <= value < MAX_COUNTER for value in row)
               or not start <= row[0] <= end for row in rows):
            raise ValueError("invalid packet-counter sample")
        pre_drops = pre_traffic = post_drops = post_traffic = post_increases = 0
        intervals_pre = intervals_post = 0
        for (left_t, left_packets, left_drops), (right_t, right_packets, right_drops) in pairwise(rows):
            elapsed = right_t - left_t
            if elapsed <= 0:
                raise ValueError("non-increasing counter times")
            if elapsed > 30 or left_t < onset <= right_t:
                continue
            packets, drops = right_packets - left_packets, right_drops - left_drops
            if packets < 0 or drops < 0 or packets + drops == 0:
                continue
            if right_t < onset:
                intervals_pre += 1
                pre_drops += drops
                pre_traffic += packets + drops
            else:
                intervals_post += 1
                post_drops += drops
                post_traffic += packets + drops
                post_increases += drops > 0
        if intervals_pre < 2 or intervals_post < 2 or pre_traffic < 20 or post_traffic < 20:
            continue
        usable += 1
        before, after = pre_drops / pre_traffic, post_drops / post_traffic
        if post_increases >= 2 and post_drops >= 3 and after >= 2 * before and after - before >= 0.01:
            supported.add(service)
    return usable, supported
