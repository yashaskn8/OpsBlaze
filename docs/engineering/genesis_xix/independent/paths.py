from pathlib import Path
import os

HERE = Path(__file__).resolve().parent
BASE = Path(os.environ.get("OPSBLAZE_REPO") or HERE.parents[3]).resolve()
OUTPUT = Path(
    os.environ.get("OPSBLAZE_AUDIT_OUTPUT", Path.cwd() / "genesis19-audit-output")
).resolve()


def rss_kib():
    try:
        import resource, sys

        n = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return n / 1024 if sys.platform == "darwin" else n
    except ImportError:
        return None
