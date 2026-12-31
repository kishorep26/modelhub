"""The serverless deployment installs from pyproject.toml, not from requirements.lock.

A new deployment once installed scikit-learn 1.10 while every production model had been
trained with 1.9, and the API refused to load them. These tests keep the two files in step.
"""

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


def _declared(name: str) -> Requirement:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    found = [Requirement(dep) for dep in project["dependencies"]]
    return next(req for req in found if req.name == name)


def _locked(name: str) -> Version:
    lock = (ROOT / "requirements.lock").read_text()
    match = re.search(rf"^{re.escape(name)}==(\S+)$", lock, re.M)
    assert match, f"{name} is not pinned in requirements.lock"
    return Version(match.group(1))


def test_scikit_learn_is_held_to_the_minor_version_the_lock_tests() -> None:
    declared, locked = _declared("scikit-learn"), _locked("scikit-learn")
    assert locked in declared.specifier
    next_minor = Version(f"{locked.major}.{locked.minor + 1}.0")
    assert next_minor not in declared.specifier, (
        "pyproject.toml lets a deployment install a scikit-learn minor that no production "
        "model was trained with"
    )
