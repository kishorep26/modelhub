"""Vercel entrypoint: the Python runtime serves the ASGI ``app`` defined here.

``src/`` is put on the import path so this works whether or not the project itself was
installed. Settings come from environment variables; see docs/deploy.md.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from modelhub.serving.app import create_app

app = create_app()
