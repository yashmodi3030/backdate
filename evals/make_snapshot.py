"""Saves a sandbox image with a compiler, common headers and the Python versions Backdate uses. Usage: python evals/make_snapshot.py

Prints its id, which goes into SANDBOX_SNAPSHOT. Without that variable everything still works, but old packages that must be compiled do not install.
"""
import sys
import time
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
load_dotenv(HERE.parent / ".env.local")
from vercel.sandbox import sync as sandbox  # noqa: E402

STEPS = [
    "sudo apt-get update -q && sudo DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends gcc g++ make cmake pkg-config swig "
    "libffi-dev libssl-dev zlib1g-dev libxml2-dev libxslt1-dev libcrypt-dev libcairo2-dev libgirepository1.0-dev libgl1 libglib2.0-0t64",
    "uv python install 3.8 3.9 3.10 3.11 3.12 3.13 3.14",
    "sudo apt-get clean; rm -rf ~/.cache/uv; df -h / | tail -1; uv python list --only-installed",
]
box = sandbox.create_sandbox(execution_time_limit=900, persistent=False)
for step in STEPS:
    started, result = time.time(), box.run_command("bash", ["-c", step], capture_output=True, kill_after=600)
    print(f"{time.time() - started:.0f} s, exit {result.returncode}: {step[:60]}\n{(result.stdout + result.stderr).decode()[-600:]}", flush=True)
    if result.returncode:
        sys.exit("Stopped, nothing was saved.")
saved = box.snapshot(expiration=timedelta(days=30))
print(saved.id if hasattr(saved, "id") else saved, getattr(saved, "size_bytes", None))
