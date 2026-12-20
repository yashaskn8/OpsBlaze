"""Validate a reviewed role-to-private-address staging policy, without network I/O."""

import json
from ipaddress import ip_address, ip_network

MAX_POLICY_BYTES = 8192
MAX_PEERS_PER_ROLE = 8
PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")))
ROLE_DEPENDENCIES = {
    "opsblaze-api.service": frozenset({"postgresql", "temporal", "telemetry", "identity"}),
    "opsblaze-dispatcher.service": frozenset({"postgresql", "temporal", "telemetry"}),
    "opsblaze-worker.service": frozenset({"postgresql", "temporal", "telemetry"}),
    "opsblaze-projector.service": frozenset({"postgresql", "telemetry"}),
    "opsblaze-state-age.service": frozenset({"postgresql", "telemetry"}),
    "opsblaze-maintenance.service": frozenset({"postgresql", "telemetry"}),
}


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate network policy key")
        result[key] = value
    return result


def read_policy(path, role):
    with path.open("rb") as file:
        raw = file.read(MAX_POLICY_BYTES + 1)
    if len(raw) > MAX_POLICY_BYTES:
        raise ValueError("network policy file is too large")
    data = json.loads(raw, object_pairs_hook=unique_keys)
    if (not isinstance(data, dict) or set(data) != {"version", "roles"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["roles"], dict) or not set(data["roles"]) <= set(ROLE_DEPENDENCIES)):
        raise ValueError("invalid distributed staging network policy")
    if role not in data["roles"]:
        raise ValueError("network policy does not name the selected role")
    by_role = {}
    for name, dependencies in data["roles"].items():
        if not isinstance(dependencies, dict) or not dependencies or not set(dependencies) <= ROLE_DEPENDENCIES[name]:
            raise ValueError("unapproved dependency type for systemd role")
        approved = set()
        for values in dependencies.values():
            if not isinstance(values, list) or not 1 <= len(values) <= MAX_PEERS_PER_ROLE:
                raise ValueError("invalid number of private peers")
            for address in values:
                if not isinstance(address, str) or "%" in address:
                    raise ValueError("peer must be a private literal host address")
                try:
                    ip = ip_address(address)
                except ValueError:
                    raise ValueError("peer must be a private literal host address") from None
                if not any(ip in net for net in PRIVATE):
                    raise ValueError("peer must be a private literal host address")
                if ip in approved:
                    raise ValueError("duplicate peer for systemd role")
                approved.add(ip)
                if len(approved) > MAX_PEERS_PER_ROLE:
                    raise ValueError("too many private peers for systemd role")
        by_role[name] = tuple(f"{ip}/{ip.max_prefixlen}" for ip in sorted(approved, key=lambda ip: (ip.version, int(ip))))
    return by_role[role]
