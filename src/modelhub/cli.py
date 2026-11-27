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

    args = p.parse_args(argv)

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

    if args.cmd == "create-key":
        from modelhub.serving.security import KeyStore

        db, _ = _registry()
        print(KeyStore(db).create(args.name, args.role))
        return 0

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
    elif args.cmd == "drift":
        from modelhub.monitoring.drift import run_drift_check

        r = run_drift_check(db, reg, args.model, args.hours)
        print(json.dumps({"n_samples": r.n_samples, "drifted": r.drifted,
                          "features": r.features}, indent=2))  # fmt: skip
    return 0


def _bootstrap(reg: Registry, configs: list[str]) -> int:
    from modelhub.registry import NotFound
    from modelhub.storage import IntegrityError
    from modelhub.training.common import load_config
    from modelhub.training.runner import run

    log = logging.getLogger("modelhub.bootstrap")
    for cfg_path in configs:
        name = load_config(cfg_path)["model_name"]
        try:
            info = reg.get_version(name, "production")
            reg.store.verify(info.artifact_uri, info.artifact_sha256)
            log.info("%s@production -> v%d present and verified; skipping", name, info.version)
            continue
        except (NotFound, FileNotFoundError, IntegrityError) as e:
            log.info("%s needs training: %s", name, e)
        run(cfg_path, out_root=get_settings().artifact_root, registry=reg, alias="production")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
