"""Serve the Community workbench and API together on IPv4 loopback."""

import argparse
from pathlib import Path


def workbench_application(frontend_dir: Path):
    # Do not load the heavyweight API/ML graph until startup checks succeed.
    from fastapi import Request
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    from backend.api import app

    async def oidc_callback(_request: Request) -> FileResponse:
        return FileResponse(frontend_dir / "index.html", media_type="text/html")

    app.add_route("/auth/callback", oidc_callback, methods=["GET"], include_in_schema=False)
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="workbench")
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend-dir", type=Path, default=Path("frontend/dist"))
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if not (args.frontend_dir / "index.html").is_file():
        parser.error("the frontend build is missing index.html")
    from backend.settings import get_settings

    try:
        get_settings()
    except ValueError as exc:
        parser.error(str(exc))

    import uvicorn

    uvicorn.run(workbench_application(args.frontend_dir), host="127.0.0.1", port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
