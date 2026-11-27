"""ASGI entrypoint: `uvicorn modelhub.serving.main:app`."""

import logging

from modelhub.serving.app import create_app

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
app = create_app()
