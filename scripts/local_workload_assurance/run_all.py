"""Run all scoped live fixture phases in a new external output directory."""

import os
import subprocess
import sys
from argparse import ArgumentParser
from pathlib import Path

parser = ArgumentParser(description=__doc__)
parser.add_argument("--output-dir", type=Path, required=True)
parser.add_argument("--source-root", type=Path)
parser.add_argument("--reported-archive-commit")
args = parser.parse_args()
output = args.output_dir.resolve()
if output.exists() and any(output.iterdir()):
    parser.error(
        "output directory must be absent or empty, to preserve earlier evidence"
    )
env = {
    **os.environ,
    "OPSBLAZE_BENCH_OUTPUT_DIR": str(output),
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}
if args.source_root:
    env["OPSBLAZE_BENCH_SOURCE_ROOT"] = str(args.source_root.resolve())
if args.reported_archive_commit:
    env["OPSBLAZE_BENCH_REPORTED_ARCHIVE_COMMIT"] = args.reported_archive_commit
for name in (
    "benchmark.py",
    "parallel_trace.py",
    "timed_serial.py",
    "qualify_adapter.py",
):
    subprocess.run(
        [sys.executable, str(Path(__file__).parent / name)], env=env, check=True
    )
