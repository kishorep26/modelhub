"""Model registry: versioned artifacts + metadata, aliases with promote/rollback."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelhub.db import (
    AliasEvent,
    Database,
    ModelAlias,
    ModelVersion,
    RegisteredModel,
    utcnow,
)
from modelhub.storage import BlobArtifactStore, LocalArtifactStore

ALIASES = ("production", "staging")


class RegistryError(Exception):
    pass


class NotFound(RegistryError):
    pass


class Conflict(RegistryError):
    """The alias moved between read and write; the caller should re-read and retry."""


ANY: object = object()  # sentinel: "don't check the current alias value"
MAX_VERSION = 2**31 - 1


def parse_ref(ref: str | int) -> int | str:
    """A version number (1..2^31-1) or a known alias. Anything else is NotFound.

    Uses isdecimal() + isascii(): str.isdigit() accepts "²", which int() then rejects.
    """
    if isinstance(ref, int):
        version = ref
    elif ref.isascii() and ref.isdecimal():
        if len(ref) > 10:
            raise NotFound(f"version {ref[:12]}... out of range")
        version = int(ref)
    elif ref in ALIASES:
        return ref
    else:
        raise NotFound(f"unknown version or alias {ref[:40]!r}")
    if not 1 <= version <= MAX_VERSION:
        raise NotFound(f"version {version} out of range")
    return version


@dataclass(frozen=True)
class VersionInfo:
    model_name: str
    version: int
    flavor: str
    artifact_uri: str
    artifact_sha256: str
    data_sha256: str
    git_sha: str
    params: dict[str, Any]
    metrics: dict[str, Any]
    extra: dict[str, Any]
    created_at: str
    aliases: tuple[str, ...]


class Registry:
    def __init__(self, db: Database, store: LocalArtifactStore | BlobArtifactStore) -> None:
        self.db = db
        self.store = store

    # ---------- writes ----------
    def register(
        self,
        *,
        model_name: str,
        flavor: str,
        task: str,
        description: str,
        artifact_path: Path,
        data_sha256: str,
        git_sha: str,
        params: dict[str, Any],
        metrics: dict[str, Any],
        extra: dict[str, Any],
    ) -> int:
        with self.db.session() as s:
            model = s.get(RegisteredModel, model_name)
            if model is None:
                s.add(
                    RegisteredModel(
                        name=model_name, flavor=flavor, task=task, description=description
                    )
                )
                s.flush()
            elif model.flavor != flavor:
                raise RegistryError(f"{model_name} is flavor {model.flavor}, not {flavor}")
            # Lock the model row so concurrent registrations get distinct version numbers.
            s.execute(
                select(RegisteredModel).where(RegisteredModel.name == model_name).with_for_update()
            )
            latest = s.scalar(
                select(func.max(ModelVersion.version)).where(ModelVersion.model_name == model_name)
            )
            version = (latest or 0) + 1
            uri, digest = self.store.put(artifact_path)
            s.add(
                ModelVersion(
                    model_name=model_name,
                    version=version,
                    artifact_uri=uri,
                    artifact_sha256=digest,
                    data_sha256=data_sha256,
                    git_sha=git_sha,
                    params=params,
                    metrics=metrics,
                    extra=extra,
                )
            )
        return version

    def set_alias(
        self,
        model_name: str,
        alias: str,
        version: int,
        actor: str = "system",
        expected_version: int | object | None = ANY,
    ) -> None:
        """Point `alias` at `version` (a "promote").

        `expected_version` turns the move into a compare-and-swap: pass the version you
        believe the alias currently holds (or None for "unset") and the move fails with
        `Conflict` if someone else moved it first. No-op moves are rejected.
        """
        self._check_alias(alias)
        with self.db.session() as s:
            self._require_version(s, model_name, version)
            row = self._lock_alias(s, model_name, alias)
            current = row.version if row else None
            if expected_version is not ANY and current != expected_version:
                raise Conflict(f"{model_name}@{alias} is v{current}, expected v{expected_version}")
            if current == version:
                raise RegistryError(f"{model_name}@{alias} already points at v{version}")
            self._swap(s, model_name, alias, current, version)
            s.add(
                AliasEvent(
                    model_name=model_name, alias=alias, from_version=current,
                    to_version=version, action="promote", actor=actor,
                )
            )  # fmt: skip

    def rollback_target(self, model_name: str, alias: str) -> tuple[int, int]:
        """(current, target) for a rollback, without moving anything."""
        self._check_alias(alias)
        with self.db.session() as s:
            row = s.get(ModelAlias, (model_name, alias))
            if row is None:
                raise NotFound(f"{model_name}@{alias} is not set")
            return row.version, self._previous(s, model_name, alias, row.version)

    def rollback(
        self,
        model_name: str,
        alias: str,
        actor: str = "system",
        expected_current: int | None = None,
    ) -> int:
        """Undo the most recent promote of `alias` that hasn't been undone yet.

        Alias history is treated as a stack: promotes push, rollbacks pop. So
        v1 -> v2 -> v3, rollback, rollback lands on v1 (not back on v3), and a rollback
        with nothing left to undo fails instead of toggling. Read + move happen in one
        transaction with the alias row locked (Postgres) and a compare-and-swap update
        (all databases), so concurrent moves cannot interleave.
        """
        self._check_alias(alias)
        with self.db.session() as s:
            row = self._lock_alias(s, model_name, alias)
            if row is None:
                raise NotFound(f"{model_name}@{alias} is not set")
            current = row.version
            if expected_current is not None and current != expected_current:
                raise Conflict(f"{model_name}@{alias} moved to v{current} concurrently")
            target = self._previous(s, model_name, alias, current)
            self._require_version(s, model_name, target)
            self._swap(s, model_name, alias, current, target)
            s.add(
                AliasEvent(
                    model_name=model_name, alias=alias, from_version=current,
                    to_version=target, action="rollback", actor=actor,
                )
            )  # fmt: skip
            return target

    # ---------- alias internals ----------
    @staticmethod
    def _check_alias(alias: str) -> None:
        if alias not in ALIASES:
            raise RegistryError(f"unknown alias {alias!r}; expected one of {ALIASES}")

    @staticmethod
    def _require_version(s: Session, model_name: str, version: int) -> None:
        exists = s.scalar(
            select(ModelVersion.id).where(
                ModelVersion.model_name == model_name, ModelVersion.version == version
            )
        )
        if exists is None:
            raise NotFound(f"{model_name} v{version} does not exist")

    @staticmethod
    def _lock_alias(s: Session, model_name: str, alias: str) -> ModelAlias | None:
        # FOR UPDATE serialises concurrent movers on Postgres; SQLite ignores it, which
        # is why _swap() is additionally a compare-and-swap.
        return s.scalar(
            select(ModelAlias)
            .where(ModelAlias.model_name == model_name, ModelAlias.alias == alias)
            .with_for_update()
        )

    @staticmethod
    def _swap(s: Session, model_name: str, alias: str, current: int | None, new: int) -> None:
        if current is None:
            try:
                s.add(ModelAlias(model_name=model_name, alias=alias, version=new))
                s.flush()
            except IntegrityError as e:  # two first-time promotes raced on the PK
                raise Conflict(f"{model_name}@{alias} was set concurrently") from e
            return
        result = s.execute(
            update(ModelAlias)
            .where(
                ModelAlias.model_name == model_name,
                ModelAlias.alias == alias,
                ModelAlias.version == current,
            )
            .values(version=new, updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if getattr(result, "rowcount", 1) != 1:
            raise Conflict(f"{model_name}@{alias} moved concurrently; retry")

    @staticmethod
    def _previous(s: Session, model_name: str, alias: str, current: int) -> int:
        events = s.scalars(
            select(AliasEvent)
            .where(AliasEvent.model_name == model_name, AliasEvent.alias == alias)
            .order_by(AliasEvent.id)
        ).all()
        stack: list[int] = []
        for ev in events:
            if ev.action == "rollback":
                if stack:
                    stack.pop()
            else:
                stack.append(ev.to_version)
        if len(stack) < 2 or stack[-1] != current:
            raise RegistryError(f"no earlier version to roll {model_name}@{alias} back to")
        return stack[-2]

    # ---------- reads ----------
    def list_models(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            models = s.scalars(select(RegisteredModel).order_by(RegisteredModel.name)).all()
            out = []
            for m in models:
                aliases = {
                    a.alias: a.version
                    for a in s.scalars(select(ModelAlias).where(ModelAlias.model_name == m.name))
                }
                n = s.scalar(
                    select(func.count(ModelVersion.id)).where(ModelVersion.model_name == m.name)
                )
                out.append(
                    {
                        "name": m.name,
                        "flavor": m.flavor,
                        "task": m.task,
                        "description": m.description,
                        "aliases": aliases,
                        "n_versions": n or 0,
                    }
                )
            return out

    def resolve(self, model_name: str, ref: str | int) -> int:
        """Resolve "3", 3 or "production" to a concrete version number."""
        parsed = parse_ref(ref)
        if isinstance(parsed, int):
            return parsed
        with self.db.session() as s:
            row = s.get(ModelAlias, (model_name, parsed))
            if row is None:
                raise NotFound(f"{model_name}@{ref} is not set")
            return row.version

    def get_version(self, model_name: str, ref: str | int) -> VersionInfo:
        version = self.resolve(model_name, ref)
        with self.db.session() as s:
            mv = s.scalar(
                select(ModelVersion).where(
                    ModelVersion.model_name == model_name, ModelVersion.version == version
                )
            )
            if mv is None:
                raise NotFound(f"{model_name} v{version} does not exist")
            model = s.get(RegisteredModel, model_name)
            assert model is not None
            aliases = tuple(
                a.alias
                for a in s.scalars(
                    select(ModelAlias).where(
                        ModelAlias.model_name == model_name, ModelAlias.version == version
                    )
                )
            )
            return _to_info(mv, model.flavor, aliases)

    def list_versions(self, model_name: str) -> list[VersionInfo]:
        with self.db.session() as s:
            model = s.get(RegisteredModel, model_name)
            if model is None:
                raise NotFound(f"model {model_name} not found")
            alias_map: dict[int, list[str]] = {}
            for a in s.scalars(select(ModelAlias).where(ModelAlias.model_name == model_name)):
                alias_map.setdefault(a.version, []).append(a.alias)
            rows = s.scalars(
                select(ModelVersion)
                .where(ModelVersion.model_name == model_name)
                .order_by(ModelVersion.version.desc())
            ).all()
            return [_to_info(r, model.flavor, tuple(alias_map.get(r.version, []))) for r in rows]

    def alias_history(self, model_name: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.session() as s:
            rows = s.scalars(
                select(AliasEvent)
                .where(AliasEvent.model_name == model_name)
                .order_by(AliasEvent.id.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "alias": r.alias,
                    "from_version": r.from_version,
                    "to_version": r.to_version,
                    "action": r.action,
                    "actor": r.actor,
                    "at": r.created_at.isoformat(),
                }
                for r in rows
            ]


def _to_info(mv: ModelVersion, flavor: str, aliases: tuple[str, ...]) -> VersionInfo:
    return VersionInfo(
        model_name=mv.model_name,
        version=mv.version,
        flavor=flavor,
        artifact_uri=mv.artifact_uri,
        artifact_sha256=mv.artifact_sha256,
        data_sha256=mv.data_sha256,
        git_sha=mv.git_sha,
        params=mv.params,
        metrics=mv.metrics,
        extra=mv.extra,
        created_at=mv.created_at.isoformat(),
        aliases=aliases,
    )
