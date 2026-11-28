"""`modelhub` command-line interface."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from modelhub.config import get_settings
from modelhub.db import Database
from modelhub.registry import Registry
from modelhub.storage import LocalArtifactStore

_open_dbs: list[Database] = []


def _registry() -> tuple[Database, Registry]:
    s = get_settings()
    db = Database(s.database_url)
    _open_dbs.append(db)
    db.create_all()
    return db, Registry(db, LocalArtifactStore(s.artifact_root))


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    finally:
        while _open_dbs:  # close pooled connections before interpreter shutdown
            _open_dbs.pop().engine.dispose()


def _main(argv: list[str] | None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="modelhub")
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("train", help="train from a config; gate; optionally register")
    t.add_argument("configs", nargs="+")
    t.add_argument("--register", action="store_true")
    t.add_argument("--alias", choices=["production", "staging"])
    t.add_argument("--reference", default="configs/reference_metrics.json")
    t.add_argument("--no-gate", action="store_true", help="report gate failures but don't fail")
    t.add_argument("--out", default=None, help="run output dir (default: artifact root)")

    pr = sub.add_parser("promote", help="point an alias at a version")
    pr.add_argument("model")
    pr.add_argument("version", type=int)
    pr.add_argument("--alias", default="production", choices=["production", "staging"])

    rb = sub.add_parser("rollback", help="move an alias back to its previous version")
    rb.add_argument("model")
    rb.add_argument("--alias", default="production", choices=["production", "staging"])

    sub.add_parser("list", help="list models, versions and aliases")

    b = sub.add_parser(
        "bootstrap",
        help="idempotent: train+register+promote any config whose model has no usable "
        "production version (used by docker-compose and the Fly.io start script)",
    )
    b.add_argument("configs", nargs="+")

    d = sub.add_parser("drift", help="run the data-drift check over logged predictions")
    d.add_argument("--model", required=True)
    d.add_argument("--hours", type=int, default=24)

    k = sub.add_parser("create-key", help="create (or rotate) an API key; prints the secret once")
    k.add_argument("name")
    k.add_argument("--role", default="predict", choices=["admin", "predict"])

    rk = sub.add_parser(
        "revoke-key",
        help="delete an API key (running APIs stop accepting it within key_cache_seconds)",
    )
    rk.add_argument("name")

    pl = sub.add_parser("prune-logs", help="delete prediction logs older than N days")
    pl.add_argument("--days", type=int, default=30)

    args = p.parse_args(argv)

    if args.cmd in ("train", "bootstrap"):
        try:
            import pandas  # noqa: F401
            import pandera  # noqa: F401
        except ImportError:
            print(
                "training needs the [train] extra: pip install 'modelhub[train]'", file=sys.stderr
            )
            return 2

    if args.cmd == "train":
        from modelhub.training.runner import GateFailed, run

        registry = _registry()[1] if args.register else None
        out = Path(args.out) if args.out else get_settings().artifact_root
        failed = False
        for cfg in args.configs:
            try:
                summary = run(
                    cfg,
                    out_root=out,
                    registry=registry,
                    alias=args.alias,
                    reference_path=Path(args.reference),
                    enforce_gate=not args.no_gate,
                )
                print(json.dumps({k_: summary[k_] for k_ in ("model_name", "metrics")}, indent=2))
            except GateFailed as e:
                print(f"GATE FAILED: {e}", file=sys.stderr)
                failed = True
        return 1 if failed else 0

    if args.cmd in ("create-key", "revoke-key"):
        from modelhub.serving.security import KeyStore

        db, _ = _registry()
        keys = KeyStore(db, get_settings().key_pepper)
        if args.cmd == "create-key":
            print(keys.create(args.name, args.role))
            return 0
        if keys.revoke(args.name):
            print(f"revoked {args.name}")
            return 0
        print(f"no key named {args.name}", file=sys.stderr)
        return 1

    db, reg = _registry()
    if args.cmd == "bootstrap":
        return _bootstrap(reg, args.configs)
    if args.cmd == "promote":
        reg.set_alias(args.model, args.alias, args.version, actor="cli")
        print(f"{args.model}@{args.alias} -> v{args.version}")
    elif args.cmd == "rollback":
        v = reg.rollback(args.model, args.alias, actor="cli")
        print(f"{args.model}@{args.alias} rolled back to v{v}")
    elif args.cmd == "list":
        for m in reg.list_models():
            print(f"{m['name']} ({m['flavor']}) aliases={m['aliases']} versions={m['n_versions']}")
    elif args.cmd == "prune-logs":
        from datetime import UTC, datetime, timedelta

        from sqlalchemy import delete

        from modelhub.db import PredictionLog

        cutoff = datetime.now(UTC) - timedelta(days=args.days)
        with db.session() as s:
            n = s.execute(delete(PredictionLog).where(PredictionLog.created_at < cutoff))
        print(f"deleted {getattr(n, 'rowcount', 0)} prediction log rows older than {args.days}d")
    elif args.cmd == "drift":
        from modelhub.monitoring.drift import run_drift_check

        r = run_drift_check(db, reg, args.model, args.hours)
        print(json.dumps({"n_samples": r.n_samples, "drifted": r.drifted,
                          "features": r.features}, indent=2))  # fmt: skip
    return 0


def _bootstrap(reg: Registry, configs: list[str]) -> int:
    """Make sure every config's model has a loadable production version.

    Never raises for a single model: a failed training run or gate is logged and the
    next model is processed, so a container start script can still bring the API up
    (serving whatever is loadable) instead of crash-looping. Exit code 1 signals that at
    least one model has no usable production version.
    """
    from modelhub.registry import NotFound
    from modelhub.serving.flavors import FLAVORS
    from modelhub.serving.model_cache import LOAD_ERRORS
    from modelhub.training.common import load_config
    from modelhub.training.runner import run

    log = logging.getLogger("modelhub.bootstrap")
    ok = True
    reference = Path("configs/reference_metrics.json")
    for cfg_path in configs:
        name = load_config(cfg_path)["model_name"]
        try:
            info = reg.get_version(name, "production")
            data = reg.store.read_verified(info.artifact_uri, info.artifact_sha256)
            FLAVORS[info.flavor].load(data, info.extra)
            log.info("%s@production -> v%d verified and loadable; skipping", name, info.version)
            continue
        except (NotFound, *LOAD_ERRORS) as e:
            log.info("%s needs training: %s", name, e)
        try:
            run(
                cfg_path,
                out_root=get_settings().artifact_root,
                registry=reg,
                alias="production",
                reference_path=reference if reference.exists() else None,
            )
        except Exception:
            ok = False
            log.exception("bootstrap could not produce a production version of %s", name)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
