"""Render an opt-in local-only drop-in; never install or start a service."""

import argparse
from pathlib import Path

from scripts.check_native_services import SERVICE_COMMANDS, check_native_services
from scripts.titan_network_policy import read_policy

TITAN_ROLES = tuple(name for name, (_, credential_file, _) in SERVICE_COMMANDS.items() if credential_file)
PYTHON = "/srv/opsblaze/.venv/bin/python -I -B -u"
PREFIX = "/usr/bin/env OPSBLAZE_INFERENCE_MODE=local_only"


def render_dropin(name: str, *, loopback_only: bool = False, distributed_policy: Path | None = None) -> str:
    if name not in TITAN_ROLES:
        raise ValueError("not a TITAN Python service")
    if loopback_only and distributed_policy is not None:
        raise ValueError("choose one network mode")
    community = SERVICE_COMMANDS[name][2]
    if name == "opsblaze-api.service":
        command = f"{PYTHON} -m uvicorn backend.titan_api:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers"
    else:
        python, sep, module = community.partition(" -m ")
        if python != "/srv/opsblaze/.venv/bin/python" or not sep or not module:
            raise ValueError("unexpected base service command")
        command = f"{PYTHON} -m {module}"
    dropin = ("[Service]\n"
            "ExecStart=\n"
            f"ExecStart={PREFIX} {command}\n"
            "UnsetEnvironment=OPENAI_API_KEY OPENAI_BASE_URL OPENAI_ORG_ID OPENAI_PROJECT_ID\n")

    if loopback_only or distributed_policy is not None:
        # Reset unit-level allows before adding the isolated staging policy.
        peers = read_policy(distributed_policy, name) if distributed_policy is not None else ()
        # The transient systemd parser accepts the localhost keyword only alone.
        allow = " ".join(("127.0.0.0/8", "::1/128", *peers)) if peers else "localhost"
        dropin += f"IPAddressAllow=\nIPAddressAllow={allow}\nIPAddressDeny=any\n"
    return dropin


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=TITAN_ROLES)
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--loopback-only", action="store_true", help="deny non-loopback IPv4/IPv6 for isolated staging")
    network.add_argument("--distributed-policy", type=Path, help="allow reviewed private exact hosts for one role")
    args = parser.parse_args()
    if failures := check_native_services():
        parser.exit(1, "\n".join(failures) + "\n")
    try:
        dropin = render_dropin(args.role, loopback_only=args.loopback_only, distributed_policy=args.distributed_policy)
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f"Invalid staging network policy ({type(exc).__name__}).\n")
    print(dropin, end="")


if __name__ == "__main__":
    main()
