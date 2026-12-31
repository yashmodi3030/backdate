"""Builds the E2B image: uv, a compiler, common headers and the Python versions Backdate uses. Usage: python evals/make_e2b_template.py"""
import sys
from pathlib import Path

from dotenv import load_dotenv
from e2b import Template

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
load_dotenv(HERE.parent / ".env")
from backdate.e2b_box import TEMPLATE  # noqa: E402

image = (Template().from_ubuntu_image("24.04")
         .apt_install("ca-certificates curl git gcc g++ make cmake pkg-config swig libffi-dev libssl-dev zlib1g-dev libxml2-dev libxslt1-dev "
                      "libcrypt-dev libcairo2-dev libgirepository1.0-dev libgl1 libglib2.0-0t64".split())
         .run_cmd("curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh", user="root")
         .run_cmd("uv python install 3.8 3.9 3.10 3.11 3.12 3.13 3.14"))
built = Template.build(image, TEMPLATE, cpu_count=2, memory_mb=2048, on_build_logs=lambda e: print(e.message[-160:], flush=True))
print(built)
