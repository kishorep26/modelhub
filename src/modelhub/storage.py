"""Content-addressed artifact storage.

Artifacts are stored under their own SHA-256 (`sha256/<digest>/<filename>`), so identical
artifacts are stored once, a stored file can never be silently replaced by a different
one under the same URI, and the registry's `artifact_sha256` doubles as the address.

Backends:
* `LocalArtifactStore` (`file://`): a directory or mounted volume (Docker / Fly.io).
* `BlobArtifactStore` (`blob://`): a *private* Vercel Blob store (Vercel Functions). Reads
  are verified against the registry's SHA-256 and cached under /tmp, so a warm function
  instance downloads each artifact at most once.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from modelhub.config import Settings


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class ArtifactStore(Protocol):
    scheme: str

    def put(self, src: Path) -> tuple[str, str]: ...
    def read_verified(self, uri: str, expected_sha256: str) -> bytes: ...


class IntegrityError(RuntimeError):
    pass


def _atomic_write(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # write-then-rename so a crash never leaves a truncated file at the final path
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    Path(tmp).replace(dest)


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
            _atomic_write(dest, data)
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


class BlobArtifactStore:
    """Private Vercel Blob store. URIs look like `blob://<prefix>/sha256/<digest>/<name>`.

    Credentials come from the environment (BLOB_READ_WRITE_TOKEN, or BLOB_STORE_ID plus
    the deployment's OIDC token on Vercel); the official `vercel-blob` SDK reads them.
    """

    scheme = "blob"

    def __init__(self, prefix: str, cache_dir: Path, client: Any = None) -> None:
        if client is None:
            from vercel.blob import sync as client
        self._blob = client
        self.prefix = prefix.strip("/")
        self.cache_dir = cache_dir

    def _pathname(self, digest: str, name: str) -> str:
        parts = [self.prefix, "sha256", digest, name] if self.prefix else ["sha256", digest, name]
        return "/".join(parts)

    def put(self, src: Path) -> tuple[str, str]:
        data = src.read_bytes()
        digest = sha256_bytes(data)
        pathname = self._pathname(digest, src.name)
        try:
            self._blob.head_blob(pathname)  # content-addressed: already uploaded
        except self._blob.BlobNotFoundError:
            self._blob.put_blob(
                pathname,
                data,
                access="private",
                content_type="application/octet-stream",
                allow_overwrite=False,
            )
        return f"{self.scheme}://{pathname}", digest

    def _parse(self, uri: str) -> str:
        prefix = f"{self.scheme}://"
        if not uri.startswith(prefix):
            raise ValueError(f"unsupported artifact uri for blob store: {uri}")
        pathname = uri[len(prefix) :]
        if ".." in pathname.split("/") or pathname.startswith("/"):
            raise ValueError("invalid artifact pathname")
        return pathname

    def read_verified(self, uri: str, expected_sha256: str) -> bytes:
        pathname = self._parse(uri)
        cached = self.cache_dir / expected_sha256
        if cached.exists():
            data = cached.read_bytes()
            if sha256_bytes(data) == expected_sha256:
                return data
            cached.unlink(missing_ok=True)  # corrupt cache entry: fall through to download
        try:
            data = bytes(self._blob.get_blob(pathname, access="private").body)
        except self._blob.BlobNotFoundError as e:
            raise FileNotFoundError(uri) from e
        actual = sha256_bytes(data)
        if actual != expected_sha256:
            raise IntegrityError(f"{uri}: sha256 mismatch ({actual} != {expected_sha256})")
        # The cache is an optimisation; a read-only or full /tmp must not fail serving.
        with contextlib.suppress(OSError):
            _atomic_write(cached, data)
        return data


def make_store(settings: Settings) -> LocalArtifactStore | BlobArtifactStore:
    if settings.storage_backend == "vercel_blob":
        return BlobArtifactStore(settings.blob_prefix, settings.blob_cache_dir)
    return LocalArtifactStore(settings.artifact_root)
