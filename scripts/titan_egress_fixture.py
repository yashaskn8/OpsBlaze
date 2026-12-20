"""Closed fixture endpoints for disposable systemd network policy checks."""

import argparse
import errno
import json
import signal
import socket
from contextlib import ExitStack
from pathlib import Path

LOOPBACK = ("127.0.0.1", "::1")
NON_LOOPBACK = ("192.0.2.2", "2001:db8::2")
APPROVED = ("10.249.253.2", "fd42:676f:7245::2")
ADDRESSES = (*LOOPBACK, *APPROVED, *NON_LOOPBACK)


def serve():
    with ExitStack() as stack:
        endpoints = {}
        for host in ADDRESSES:
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            listener = stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
            listener.bind((host, 0))
            listener.listen(8)
            endpoints[host] = listener.getsockname()[1]
        print(json.dumps(endpoints), flush=True)
        while True:
            signal.pause()


def validate_endpoints(endpoints):
    if (not isinstance(endpoints, dict) or set(endpoints) != set(ADDRESSES)
            or any(type(port) is not int or not 1 <= port <= 65535 for port in endpoints.values())):
        raise ValueError("only the fixed test endpoint pairs are accepted")


def check(endpoints, *, restricted, allow_approved=False):
    validate_endpoints(endpoints)
    if allow_approved and not restricted:
        raise ValueError("approved peers require a restricted test")
    for host in ADDRESSES:
        expect_block = restricted and (host in NON_LOOPBACK or host in APPROVED and not allow_approved)
        try:
            # No name resolution, redirects or outside destination. The
            # literal fixture addresses are bound by the fixture on the same host.
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            with socket.socket(family, socket.SOCK_STREAM) as client:
                client.settimeout(1.5)
                client.connect((host, endpoints[host]))
        except OSError as exc:
            if not (expect_block and (isinstance(exc, TimeoutError) or exc.errno in {errno.EPERM, errno.EACCES})):
                raise RuntimeError("a fixture endpoint failed unexpectedly") from exc
        else:
            if expect_block:
                raise RuntimeError("systemd policy permitted a non-loopback connection")
    report = {"loopback_tcp_families": 2, "non_loopback_tcp_blocked_families": 2 if restricted else 0}
    if allow_approved:
        report["approved_peer_tcp_families"] = 2
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "control", "restricted", "distributed"))
    parser.add_argument("--endpoints", type=Path)
    args = parser.parse_args()
    if args.mode == "serve":
        serve()
    elif args.endpoints is None:
        parser.error("--endpoints is required for the disposable fixture check")
    else:
        print(json.dumps(check(json.loads(args.endpoints.read_text()), restricted=args.mode != "control",
                               allow_approved=args.mode == "distributed")))


if __name__ == "__main__":
    main()
