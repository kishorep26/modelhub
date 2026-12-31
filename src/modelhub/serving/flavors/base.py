from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel

from modelhub.tenants import runtime_fingerprint, schema_fingerprint

# skops refuses to instantiate any type not on this list. Pickle would execute arbitrary
# code embedded in a malicious artifact; skops only rebuilds known, allow-listed types.
TRUSTED_TYPES = frozenset({"numpy.dtype", "sklearn.tree._tree.Tree"})


class UntrustedArtifact(RuntimeError):
    pass


class ArtifactIncompatible(RuntimeError):
    pass


def safe_loads(data: bytes, name: str = "artifact") -> Any:
    """Type-scan and deserialize the *same* bytes the caller already hash-verified."""
    # Imported here, not at the top of the module: skops pulls in scikit-learn, about a
    # second of import time that a cold serverless instance answering a registry read
    # should not pay. tests/unit/test_cold_start.py keeps it that way.
    import skops.io as sio

    untrusted = set(sio.get_untrusted_types(data=data))
    unexpected = untrusted - TRUSTED_TYPES
    if unexpected:
        raise UntrustedArtifact(f"{name} contains non-allow-listed types: {sorted(unexpected)}")
    return sio.loads(data, trusted=sorted(untrusted))


def check_compatibility(flavor: str, metadata: dict[str, Any]) -> None:
    """Refuse artifacts built for a different input contract or scikit-learn minor version.

    scikit-learn does not guarantee that estimators deserialize correctly across versions,
    and the request schema lives in code, so both are pinned per registered version.
    """
    recorded = metadata.get("runtime")
    if not recorded:
        raise ArtifactIncompatible("no runtime metadata recorded; retrain and re-register")
    want = ".".join(recorded["scikit-learn"].split(".")[:2])
    have = ".".join(runtime_fingerprint()["scikit-learn"].split(".")[:2])
    if want != have:
        raise ArtifactIncompatible(f"trained with scikit-learn {want}, serving {have}")
    if metadata.get("input_schema_sha256") != schema_fingerprint(flavor):
        raise ArtifactIncompatible("request/response schema changed since this version was trained")


class LoadedModel(Protocol):
    input_model: type[BaseModel]
    output_model: type[BaseModel]

    def check(self, items: list[Any]) -> list[dict[str, Any]]:
        """Version-specific validation beyond the static schema (422 if non-empty)."""
        ...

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

    def load(self, data: bytes, metadata: dict[str, Any]) -> LoadedModel: ...
