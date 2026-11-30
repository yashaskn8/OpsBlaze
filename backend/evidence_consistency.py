"""Cross-check recorded service grouping against the underlying alert list."""


def validate_service_counts(report, services):
    """Reject inconsistent counts before projecting evidence to an AI provider."""
    if not isinstance(services, dict) or not 1 <= len(services) <= 8:
        raise ValueError("invalid service groups")
    expected = {}
    for name, group in services.items():
        if (not isinstance(name, str) or not 1 <= len(name) <= 128
                or any(ord(char) < 32 for char in name) or not isinstance(group, dict)):
            raise ValueError("invalid service group")
        expected[name] = {"firing": 0, "pending": 0}
    unmatched = 0
    alerts = report.get("alerts")
    if not isinstance(alerts, list) or len(alerts) > 5000:
        raise ValueError("invalid alert list")
    for alert in alerts:
        if (not isinstance(alert, dict) or alert.get("state") not in ("firing", "pending")
                or not isinstance(alert.get("labels"), dict)):
            raise ValueError("invalid alert record")
        service = alert["labels"].get("service")
        if service is not None and not isinstance(service, str):
            raise ValueError("invalid alert service label")
        if service in expected:
            expected[service][alert["state"]] += 1
        else:
            unmatched += 1
    for name, group in services.items():
        for state, count in expected[name].items():
            if type(group.get(state)) is not int or group[state] != count:
                raise ValueError("service counts disagree with alerts")
    declared = report["service_evidence"].get("unmatched_alerts")
    if type(declared) is not int or declared != unmatched:
        raise ValueError("unmatched count disagrees with alerts")
