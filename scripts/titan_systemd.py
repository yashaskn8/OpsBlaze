"""Render an opt-in local-only drop-in; never install or start a service."""

import argparse

from scripts.check_native_services import SERVICE_COMMANDS, check_native_services

TITAN_ROLES = tuple(name for name, (_, credential_file, _) in SERVICE_COMMANDS.items() if credential_file)
PYTHON = "/srv/opsblaze/.venv/bin/python -I -B -u"
PREFIX = "/usr/bin/env OPSBLAZE_INFERENCE_MODE=local_only"


def render_dropin(name: str) -> str:
    if name not in TITAN_ROLES:
        raise ValueError("not a TITAN Python service")
    community = SERVICE_COMMANDS[name][2]
    if name == "opsblaze-api.service":
        command = f"{PYTHON} -m uvicorn backend.titan_api:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers"
    else:
        python, sep, module = community.partition(" -m ")
        if python != "/srv/opsblaze/.venv/bin/python" or not sep or not module:
            raise ValueError("unexpected base service command")
        command = f"{PYTHON} -m {module}"
    return ("[Service]\n"
            "ExecStart=\n"
            f"ExecStart={PREFIX} {command}\n"
            "UnsetEnvironment=OPENAI_API_KEY OPENAI_BASE_URL OPENAI_ORG_ID OPENAI_PROJECT_ID\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=TITAN_ROLES)
    args = parser.parse_args()
    if failures := check_native_services():
        parser.exit(1, "\n".join(failures) + "\n")
    print(render_dropin(args.role), end="")


if __name__ == "__main__":
    main()
