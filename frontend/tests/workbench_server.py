"""Serve the release workbench on an ephemeral loopback port and disposable DB."""

import asyncio
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn


async def serve() -> None:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    with TemporaryDirectory() as directory, socket.socket() as sock:
        os.environ.pop("OPSBLAZE_CREDENTIALS_FILE", None)
        os.environ.update(
            OPSBLAZE_DATABASE_URL=f"sqlite+aiosqlite:///{Path(directory).as_posix()}/checks.db",
            OPSBLAZE_ENVIRONMENT="development", OPSBLAZE_AI_ADVISORY_ENABLED="false",
        )
        from backend.community import workbench_application
        from backend.database import get_engine, get_session_maker
        from backend.investigator.baseline import inspect
        from backend.models import Base, Incident, SimulatorTarget, UIEvent
        from backend.schemas import IncidentCreate
        from backend.services import admit_incident

        engine = get_engine()
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = get_session_maker()
        async with sessions.begin() as session:
            session.add(SimulatorTarget(tenant_id="demo", target_id="citation-fixture", healthy=True, version=1))
            incidents = [Incident(tenant_id="paging-lab", client_key=f"paging-{number}",
                                  target_id=f"paging-fixture-{number:02d}", request_sha256="a" * 64)
                         for number in range(55)]
            session.add_all(incidents)
            await session.flush()
            session.add_all(UIEvent(tenant_id="paging-lab", incident_id=item.id, kind="ADMITTED", projection_version=1)
                            for item in incidents)
        async with sessions() as session:
            incident = await admit_incident(session, "demo", "citation-fixture", IncidentCreate(target_id="citation-fixture"))
        await inspect(sessions, "demo", incident.id, allow_memory=False)
        sock.bind(("127.0.0.1", 0))
        app = workbench_application(root / "frontend/dist")
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=False))

        def stop_on_disconnect():
            sys.stdin.buffer.read(1)
            server.should_exit = True

        Thread(target=stop_on_disconnect, daemon=True).start()
        print(f"WORKBENCH_PORT={sock.getsockname()[1]}", flush=True)
        try:
            await server.serve(sockets=[sock])
        finally:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(serve())
