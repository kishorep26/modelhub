"""The Vercel function bundle is installed without pandas (training-only extra, ~80 MB).

sklearn imports pandas opportunistically when it is installed, so "not in sys.modules" proves
nothing here. Instead, block the import entirely in a subprocess and serve real artifacts.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT = r"""
import importlib.abc, json, sys

class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("pandas", "pandera"):
            raise ImportError(f"{name} is not installed in the serving bundle")
        return None

sys.meta_path.insert(0, Block())

# Not installed means no package metadata either (importlib.metadata.version raises).
import importlib.metadata as md
_real_version = md.version
def _version(name):
    if name.lower() in ("pandas", "pandera"):
        raise md.PackageNotFoundError(name)
    return _real_version(name)
md.version = _version
from modelhub.serving.flavors import FLAVORS
from modelhub.serving.app import create_app  # the whole app module graph

spec = json.loads(sys.argv[1])
out = {}
for name, (flavor, path, extra, item) in spec.items():
    model = FLAVORS[flavor].load(open(path, "rb").read(), extra)
    items = [model.input_model.model_validate(item)]
    out[name] = model.predict(items, True)[0].model_dump()
print(json.dumps(out))
"""


def test_models_serve_without_pandas_installed(platform: dict[str, Any]) -> None:
    reg = platform["registry"]
    spec = {}
    for name, item in (
        ("car-price", {"make": "toyota", "wheel_base": 95.7, "length": 166.3, "width": 64.4,
                       "height": 53.0, "curb_weight": 2081, "engine_size": 98, "city_mpg": 30,
                       "highway_mpg": 37}),
        ("school-recommender", {"school_name": "Accelerated Learning Center", "k": 3}),
    ):  # fmt: skip
        v = reg.get_version(name, "production")
        path = str(reg.store.get_local_path(v.artifact_uri))
        spec[name] = (v.flavor, path, v.extra, item)
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT, json.dumps(spec)],
        capture_output=True, text=True, check=False, cwd=Path(__file__).resolve().parents[2],
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert 5_000 < out["car-price"]["predicted_price"] < 46_000
    assert len(out["school-recommender"]["matches"]) == 3
