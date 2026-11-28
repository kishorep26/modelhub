"""Content-addressed artifact storage.

Artifacts are stored under their own SHA-256 (`sha256/<digest>/<filename>`), so identical
artifacts are stored once, a stored file can never be silently replaced by a different
one under the same URI, and the registry's `artifact_sha256` doubles as the address.

Only a local-filesystem backend is implemented. In production the root can be a mounted
volume; an S3/R2 backend would implement the same methods.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Protocol


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class ArtifactStore(Protocol):
    def put(self, src: Path) -> tuple[str, str]: ...
    def read_verified(self, uri: str, expected_sha256: str) -> bytes: ...


class IntegrityError(RuntimeError):
    pass


class LocalArtifactStore:
    scheme = "file"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, src: Path) -> tuple[str, str]:
        data = src.read_bytes()
        digest = sha256_bytes(data)
        rel = Path("sha256") / digest / src.name
        dest = self.root / rel
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            # write-then-rename so a crash never leaves a truncated file at the final path
            fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            Path(tmp).replace(dest)
        return f"{self.scheme}://{rel.as_posix()}", digest

    def get_local_path(self, uri: str) -> Path:
        prefix = f"{self.scheme}://"
        if not uri.startswith(prefix):
            raise ValueError(f"unsupported artifact uri: {uri}")
        path = (self.root / uri[len(prefix) :]).resolve()
        if self.root not in path.parents:
            raise ValueError("artifact uri escapes artifact root")
        return path

    def read_verified(self, uri: str, expected_sha256: str) -> bytes:
        """Read the artifact once and check its hash; callers deserialize these same bytes,
        so there is no window between verifying the file and loading it."""
        data = self.get_local_path(uri).read_bytes()
        actual = sha256_bytes(data)
        if actual != expected_sha256:
            raise IntegrityError(f"{uri}: sha256 mismatch ({actual} != {expected_sha256})")
        return data

    def verify(self, uri: str, expected_sha256: str) -> Path:
        self.read_verified(uri, expected_sha256)
        return self.get_local_path(uri)
