"""Model registry: versioned artifacts + metadata, aliases with promote/rollback."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from modelhub.db import AliasEvent, Database, ModelAlias, ModelVersion, RegisteredModel
from modelhub.storage import LocalArtifactStore

ALIASES = ("production", "staging")


class RegistryError(Exception):
    pass


class NotFound(RegistryError):
    pass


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
    def __init__(self, db: Database, store: LocalArtifactStore) -> None:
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
            uri, digest = self.store.put(artifact_path, model_name, version)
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

    def set_alias(self, model_name: str, alias: str, version: int, actor: str = "system") -> None:
        self._move_alias(model_name, alias, version, action="promote", actor=actor)

    def rollback(self, model_name: str, alias: str, actor: str = "system") -> int:
        """Point `alias` back to the version it held before its most recent move."""
        with self.db.session() as s:
            current = s.get(ModelAlias, (model_name, alias))
            if current is None:
                raise NotFound(f"{model_name}@{alias} is not set")
            events = s.scalars(
                select(AliasEvent)
                .where(AliasEvent.model_name == model_name, AliasEvent.alias == alias)
                .order_by(AliasEvent.id.desc())
            ).all()
        # Walk back through history to find the version that preceded the current one.
        target: int | None = None
        for ev in events:
            if ev.to_version == current.version and ev.from_version is not None:
                target = ev.from_version
                break
        if target is None:
            raise RegistryError(f"no previous version to roll {model_name}@{alias} back to")
        self._move_alias(model_name, alias, target, action="rollback", actor=actor)
        return target

    def _move_alias(
        self, model_name: str, alias: str, version: int, *, action: str, actor: str
    ) -> None:
        if alias not in ALIASES:
            raise RegistryError(f"unknown alias {alias!r}; expected one of {ALIASES}")
        with self.db.session() as s:
            exists = s.scalar(
                select(ModelVersion.id).where(
                    ModelVersion.model_name == model_name, ModelVersion.version == version
                )
            )
            if exists is None:
                raise NotFound(f"{model_name} v{version} does not exist")
            row = s.get(ModelAlias, (model_name, alias))
            previous = row.version if row else None
            if row is None:
                s.add(ModelAlias(model_name=model_name, alias=alias, version=version))
            else:
                row.version = version
            s.add(
                AliasEvent(
                    model_name=model_name,
                    alias=alias,
                    from_version=previous,
                    to_version=version,
                    action=action,
                    actor=actor,
                )
            )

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
        if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
            return int(ref)
        with self.db.session() as s:
            row = s.get(ModelAlias, (model_name, str(ref)))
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
