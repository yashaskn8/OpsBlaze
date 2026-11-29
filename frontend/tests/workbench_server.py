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
        from backend.database import get_engine
        from backend.models import Base

        engine = get_engine()
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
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
