"""Content-addressed artifact storage.

Artifacts are stored under their own SHA-256 (`sha256/<digest>/<filename>`), so identical
artifacts are stored once, a stored file can never be silently replaced by a different
one under the same URI, and the registry's `artifact_sha256` doubles as the address.

Backends:
* `LocalArtifactStore` (`file://`): a directory or mounted volume (Docker / Fly.io).
* `BlobArtifactStore` (`blob://`): a *private* Vercel Blob store (Vercel Functions). Reads
  are verified against the registry's SHA-256 and cached under /tmp, so a warm function
  instance downloads each artifact at most once.
* `S3ArtifactStore` (`s3://`): any S3-compatible object store (AWS S3, MinIO, R2). This is
  what a multi-replica deployment uses (Kubernetes): every pod reads the same bucket, so
  the API stays stateless and can scale out. Reads are verified and cached the same way.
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


class S3ArtifactStore:
    """S3-compatible object store. URIs look like `s3://<bucket>/<prefix>/sha256/<digest>/<name>`.

    Credentials come from boto3's default chain (AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY, a
    profile, or the pod's IAM role), so nothing secret is passed through this class.
    `endpoint_url` points it at MinIO or another S3-compatible service.
    """

    scheme = "s3"

    def __init__(
        self,
        bucket: str,
        prefix: str,
        cache_dir: Path,
        *,
        endpoint_url: str | None = None,
        region: str | None = None,
        path_style: bool = False,
        client: Any = None,
    ) -> None:
        if not bucket:
            raise ValueError("MODELHUB_S3_BUCKET is required for the s3 storage backend")
        if client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as e:  # pragma: no cover - exercised only without the extra
                raise RuntimeError(
                    "the s3 storage backend needs the [s3] extra: pip install 'modelhub[s3]'"
                ) from e
            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url or None,
                region_name=region or None,
                config=Config(
                    s3={"addressing_style": "path" if path_style else "auto"},
                    retries={"max_attempts": 3, "mode": "standard"},
                    connect_timeout=3,
                    read_timeout=20,
                ),
            )
        self._s3 = client
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.cache_dir = cache_dir

    def _key(self, digest: str, name: str) -> str:
        parts = [self.prefix, "sha256", digest, name] if self.prefix else ["sha256", digest, name]
        return "/".join(parts)

    @staticmethod
    def _missing(err: Exception) -> bool:
        """True when a botocore ClientError means "no such object" (HEAD reports a bare 404)."""
        info = getattr(err, "response", None) or {}
        code = str(info.get("Error", {}).get("Code", ""))
        status = info.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in ("404", "NoSuchKey", "NotFound") or status == 404

    def put(self, src: Path) -> tuple[str, str]:
        data = src.read_bytes()
        digest = sha256_bytes(data)
        key = self._key(digest, src.name)
        try:
            self._s3.head_object(Bucket=self.bucket, Key=key)  # content-addressed: already there
        except Exception as e:
            if not self._missing(e):
                raise
            self._s3.put_object(
                Bucket=self.bucket, Key=key, Body=data, ContentType="application/octet-stream"
            )
        return f"{self.scheme}://{self.bucket}/{key}", digest

    def _parse(self, uri: str) -> str:
        prefix = f"{self.scheme}://"
        if not uri.startswith(prefix):
            raise ValueError(f"unsupported artifact uri for s3 store: {uri}")
        bucket, _, key = uri[len(prefix) :].partition("/")
        # Only the configured bucket is ever read: a registry row can't point the API at
        # some other bucket its credentials happen to reach.
        if bucket != self.bucket:
            raise ValueError(f"artifact uri is not in the configured bucket: {uri}")
        if not key or ".." in key.split("/") or key.startswith("/"):
            raise ValueError("invalid artifact key")
        return key

    def read_verified(self, uri: str, expected_sha256: str) -> bytes:
        key = self._parse(uri)
        cached = self.cache_dir / expected_sha256
        if cached.exists():
            data = cached.read_bytes()
            if sha256_bytes(data) == expected_sha256:
                return data
            cached.unlink(missing_ok=True)  # corrupt cache entry: fall through to download
        try:
            data = bytes(self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read())
        except Exception as e:
            if self._missing(e):
                raise FileNotFoundError(uri) from e
            raise
        actual = sha256_bytes(data)
        if actual != expected_sha256:
            raise IntegrityError(f"{uri}: sha256 mismatch ({actual} != {expected_sha256})")
        # The cache is an optimisation; a read-only or full disk must not fail serving.
        with contextlib.suppress(OSError):
            _atomic_write(cached, data)
        return data


AnyArtifactStore = LocalArtifactStore | BlobArtifactStore | S3ArtifactStore


def make_store(settings: Settings) -> AnyArtifactStore:
    if settings.storage_backend == "vercel_blob":
        return BlobArtifactStore(settings.blob_prefix, settings.blob_cache_dir)
    if settings.storage_backend == "s3":
        return S3ArtifactStore(
            settings.s3_bucket,
            settings.blob_prefix,
            settings.blob_cache_dir,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            path_style=settings.s3_path_style,
        )
    return LocalArtifactStore(settings.artifact_root)
