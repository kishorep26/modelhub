from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import skops.io as sio
from pydantic import BaseModel

# skops refuses to instantiate any type not on this list. Pickle would execute arbitrary
# code embedded in a malicious artifact; skops only rebuilds known, allow-listed types.
TRUSTED_TYPES = frozenset({"numpy.dtype", "sklearn.tree._tree.Tree"})


class UntrustedArtifact(RuntimeError):
    pass


def safe_load(path: Path) -> Any:
    untrusted = set(sio.get_untrusted_types(file=path))
    unexpected = untrusted - TRUSTED_TYPES
    if unexpected:
        raise UntrustedArtifact(
            f"{path.name} contains non-allow-listed types: {sorted(unexpected)}"
        )
    return sio.load(path, trusted=sorted(untrusted))


class LoadedModel(Protocol):
    input_model: type[BaseModel]
    output_model: type[BaseModel]

    def predict(self, items: list[Any], explain: bool) -> list[BaseModel]: ...

    def numeric_outputs(self, outputs: list[BaseModel]) -> list[float]:
        """Scalar per prediction, for the prediction-distribution metric."""
        ...

    def drift_inputs(self, items: list[Any]) -> list[dict[str, Any]]:
        """Feature dicts that get logged and later compared to the training profile."""
        ...


class Flavor(Protocol):
    input_model: type[BaseModel]
    output_model: type[BaseModel]

    def load(self, path: Path, metadata: dict[str, Any]) -> LoadedModel: ...
