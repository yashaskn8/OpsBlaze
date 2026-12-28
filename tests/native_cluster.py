"""Opt-in, loopback-only PostgreSQL for native integration tests."""

import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from scripts.qualify_security_ingest import _free_port, _pg_bin


@contextmanager
def migrated_cluster() -> Iterator[dict[str, str]]:
    with TemporaryDirectory(prefix="opsblaze-pg-") as tmp:
        data = str(Path(tmp) / "pg")
        port = str(_free_port())
        password = secrets.token_hex(24)
        pw_file = Path(tmp) / "initial"
        pw_file.write_text(password + "\n", encoding="ascii")
        # Ambient libpq service/hostaddr/options must not influence fixture
        # administration. This generated loopback cluster owns every connection.
        env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
        env.update(PGHOST="127.0.0.1", PGPORT=port, PGUSER="lab",
                   PGDATABASE="postgres", PGPASSWORD=password)
        subprocess.run([_pg_bin("initdb"), "-D", data, "-U", "lab", "-A", "scram-sha-256",
                        f"--pwfile={pw_file}", "--locale=C", "-E", "UTF8"], env=env, check=True)
        pw_file.unlink()
        ctl = [_pg_bin("pg_ctl"), "-D", data]
        subprocess.run([*ctl, "-l", str(Path(tmp) / "server.log"), "-o",
                        f"-h 127.0.0.1 -p {port} -c unix_socket_directories=", "start"], check=True, timeout=40,
                       env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            psql = [_pg_bin("psql"), "-X", "-v", "ON_ERROR_STOP=1"]
            roles = {"DATABASE_URL": "opsblaze", "PROJECTOR_DATABASE_URL": "opsblaze_projector",
                     "MONITORING_DATABASE_URL": "opsblaze_monitor_ci"}
            for key, role in roles.items():
                secret = secrets.token_hex(24)
                subprocess.run(psql, input=f"CREATE ROLE {role} LOGIN NOINHERIT PASSWORD '{secret}';",
                               text=True, env=env, check=True)
                env["OPSBLAZE_" + key] = f"postgresql+asyncpg://{role}:{secret}@127.0.0.1:{port}/ops_template"
            subprocess.run([_pg_bin("createdb"), "-O", "opsblaze", "ops_template"], env=env, check=True)
            for args in (["upgrade", "head"], ["check"]):
                subprocess.run([sys.executable, "-m", "alembic", *args], env=env, check=True)
            subprocess.run([*psql, "-d", "ops_template", "-f", "scripts/projector_grants.sql"], env=env, check=True)
            subprocess.run([*psql, "-d", "ops_template", "-c",
                            ("GRANT USAGE ON SCHEMA public TO opsblaze_monitor_ci; "
                            "GRANT SELECT ON public.monitoring_source TO opsblaze_monitor_ci; "
                            "GRANT SELECT, INSERT ON public.monitoring_observation, public.monitoring_run "
                            "TO opsblaze_monitor_ci;")], env=env, check=True)
            yield env
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True, timeout=30)


@contextmanager
def isolated_database(env: dict[str, str]) -> Iterator[dict[str, str]]:
    """Copy grants and schema, never records from a prior case or the developer's database."""
    name = "case_" + uuid4().hex
    subprocess.run([_pg_bin("createdb"), "-T", "ops_template", "-O", "opsblaze", name],
                   env=env, check=True, timeout=30)
    try:
        yield {key: value.removesuffix("ops_template") + name for key, value in env.items()
               if key in {"OPSBLAZE_DATABASE_URL", "OPSBLAZE_PROJECTOR_DATABASE_URL",
                          "OPSBLAZE_MONITORING_DATABASE_URL"}}
    finally:
        subprocess.run([_pg_bin("dropdb"), name], env=env, check=True, timeout=30)
