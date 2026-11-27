"""Content-addressed artifact storage.

Only a local-filesystem backend is implemented. In production the root can be a mounted
volume; an S3/R2 backend would implement the same three methods.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Protocol


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class ArtifactStore(Protocol):
    def put(self, src: Path, model_name: str, version: int) -> tuple[str, str]: ...
    def get_local_path(self, uri: str) -> Path: ...


class IntegrityError(RuntimeError):
    pass


class LocalArtifactStore:
    scheme = "file"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, src: Path, model_name: str, version: int) -> tuple[str, str]:
        digest = sha256_file(src)
        rel = Path(model_name) / f"v{version}" / src.name
        dest = self.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return f"{self.scheme}://{rel.as_posix()}", digest

    def get_local_path(self, uri: str) -> Path:
        prefix = f"{self.scheme}://"
        if not uri.startswith(prefix):
            raise ValueError(f"unsupported artifact uri: {uri}")
        path = (self.root / uri[len(prefix) :]).resolve()
        if self.root not in path.parents:
            raise ValueError("artifact uri escapes artifact root")
        return path

    def verify(self, uri: str, expected_sha256: str) -> Path:
        path = self.get_local_path(uri)
        actual = sha256_file(path)
        if actual != expected_sha256:
            raise IntegrityError(f"{uri}: sha256 mismatch ({actual} != {expected_sha256})")
        return path
