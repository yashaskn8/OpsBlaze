"""Native local-only API entry point; real effects remain outside this candidate."""

from backend.settings import get_settings


def create_app():
    if get_settings().inference_mode != "local_only":
        raise ValueError("TITAN requires OPSBLAZE_INFERENCE_MODE=local_only")
    from backend.api import app

    return app
