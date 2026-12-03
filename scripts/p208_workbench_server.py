"""Serve the release workbench with seeded PENDING approval targets and 4s TTL for P2-08 checks."""

import asyncio
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn


async def serve() -> None:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    with TemporaryDirectory(ignore_cleanup_errors=True) as directory, socket.socket() as sock:
        os.environ.pop("OPSBLAZE_CREDENTIALS_FILE", None)
        os.environ.update(
            OPSBLAZE_DATABASE_URL=f"sqlite+aiosqlite:///{Path(directory).as_posix()}/p208.db",
            OPSBLAZE_ENVIRONMENT="development",
            OPSBLAZE_AI_ADVISORY_ENABLED="false",
            OPSBLAZE_APPROVAL_TTL_SECONDS="4",
        )
        from backend.community import workbench_application
        from backend.database import get_engine, get_session_maker
        from backend.investigator.baseline import inspect
        from backend.models import Base, Incident, SimulatorTarget
        from backend.schemas import IncidentCreate
        from backend.services import admit_incident

        engine = get_engine()
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = get_session_maker()

        targets = [
            f"p208-{flow}-{width}"
            for width in (1280, 320)
            for flow in ("approve", "reject", "expire", "conflict")
        ]
        async with sessions.begin() as session:
            for tgt in targets:
                session.add(SimulatorTarget(tenant_id="demo", target_id=tgt, healthy=False, version=1))

        for tgt in targets:
            async with sessions() as session:
                incident = await admit_incident(session, "demo", tgt, IncidentCreate(target_id=tgt))
            await inspect(sessions, "demo", incident.id, allow_memory=False)
            async with sessions.begin() as session:
                row = await session.get(Incident, incident.id)
                if row is not None:
                    row.status_projection = "AWAITING_APPROVAL"
                    row.status_version += 1

        sock.bind(("127.0.0.1", 0))
        app = workbench_application(root / "frontend/dist")
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", proxy_headers=False))

        def stop_on_disconnect() -> None:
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
