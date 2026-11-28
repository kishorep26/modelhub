import itertools
import os
import threading
from pathlib import Path

import pytest

from modelhub.db import Database
from modelhub.registry import Conflict, NotFound, Registry, RegistryError, parse_ref
from modelhub.storage import LocalArtifactStore


def make_registry(tmp_path: Path, n_versions: int = 3, url: str | None = None) -> Registry:
    db = Database(url or f"sqlite:///{tmp_path / 'r.db'}")
    db.create_all()
    reg = Registry(db, LocalArtifactStore(tmp_path / "store"))
    for i in range(n_versions):
        art = tmp_path / f"a{i}" / "model.skops"
        art.parent.mkdir(parents=True, exist_ok=True)
        art.write_bytes(f"artifact {i}".encode())
        reg.register(
            model_name="m", flavor="f", task="t", description="", artifact_path=art,
            data_sha256="d", git_sha="g", params={}, metrics={}, extra={},
        )  # fmt: skip
    return reg


@pytest.fixture
def reg(tmp_path: Path) -> Registry:
    r = make_registry(tmp_path)
    yield r
    r.db.engine.dispose()


def test_rollback_walks_history_instead_of_toggling(reg: Registry) -> None:
    for v in (1, 2, 3):
        reg.set_alias("m", "production", v)
    assert reg.rollback("m", "production") == 2
    assert reg.rollback("m", "production") == 1  # used to toggle back to 3
    with pytest.raises(RegistryError, match="no earlier version"):
        reg.rollback("m", "production")
    reg.set_alias("m", "production", 3)
    assert reg.rollback("m", "production") == 1


def test_noop_promote_is_rejected_and_writes_no_event(reg: Registry) -> None:
    reg.set_alias("m", "production", 1)
    reg.set_alias("m", "production", 2)
    with pytest.raises(RegistryError, match="already points at v2"):
        reg.set_alias("m", "production", 2)
    assert len(reg.alias_history("m")) == 2
    assert reg.rollback("m", "production") == 1


def test_compare_and_swap_detects_a_concurrent_move(reg: Registry) -> None:
    reg.set_alias("m", "production", 1)
    reg.set_alias("m", "production", 2, expected_version=1)
    with pytest.raises(Conflict):
        reg.set_alias("m", "production", 3, expected_version=1)  # someone else won
    with pytest.raises(Conflict):
        reg.rollback("m", "production", expected_current=1)
    assert reg.resolve("m", "production") == 2


def test_history_from_versions_are_consistent(reg: Registry) -> None:
    for v in (1, 2, 3):
        reg.set_alias("m", "production", v)
    reg.rollback("m", "production")
    events = list(reversed(reg.alias_history("m")))
    for prev, ev in itertools.pairwise(events):
        assert ev["from_version"] == prev["to_version"]


@pytest.mark.parametrize("ref", ["²", "٣", "99999999999999999999999", "0", "-1", "canary", ""])
def test_bad_refs_are_not_found(ref: str) -> None:
    with pytest.raises(NotFound):
        parse_ref(ref)


def test_storage_is_content_addressed_and_deduplicated(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "s")
    a, b = tmp_path / "a" / "model.skops", tmp_path / "b" / "model.skops"
    for p in (a, b):
        p.parent.mkdir()
        p.write_bytes(b"same bytes")
    (uri_a, sha_a), (uri_b, sha_b) = store.put(a), store.put(b)
    assert uri_a == uri_b and sha_a == sha_b and sha_a in uri_a
    assert store.read_verified(uri_a, sha_a) == b"same bytes"


@pytest.mark.postgres
@pytest.mark.skipif(
    not os.environ.get("MODELHUB_TEST_DATABASE_URL"), reason="needs MODELHUB_TEST_DATABASE_URL"
)
def test_concurrent_promotes_serialise_on_postgres(tmp_path: Path) -> None:
    from modelhub.db import Base

    url = os.environ["MODELHUB_TEST_DATABASE_URL"]
    db = Database(url)
    Base.metadata.drop_all(db.engine)
    db.engine.dispose()
    reg = make_registry(tmp_path, n_versions=3, url=url)
    reg.set_alias("m", "production", 1)
    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def promote(v: int) -> None:
        barrier.wait()
        try:
            reg.set_alias("m", "production", v)
        except RegistryError as e:
            errors.append(e)

    threads = [threading.Thread(target=promote, args=(v,)) for v in (2, 3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    events = list(reversed(reg.alias_history("m")))
    # Both promotes applied in some order, and each recorded the real previous version.
    assert not errors
    assert [e["from_version"] for e in events] == [None, 1, events[1]["to_version"]]
    reg.db.engine.dispose()
    cleanup = Database(url)
    Base.metadata.drop_all(cleanup.engine)
    cleanup.engine.dispose()
