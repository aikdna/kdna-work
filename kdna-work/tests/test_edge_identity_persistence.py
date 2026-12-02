"""Wave E · Pillar E4: stable desktop Ed25519 identity persistence tests.

Verifies:
  1. ``coworker.edge.identity_store`` atomically persists ONLY the 32-byte Ed25519
     identity seed with ``0o600`` permissions (atomic ``O_CREAT | O_EXCL`` creation,
     concurrent race convergence, explicit rotation, symlink/corruption refusal).
  2. ``EdgeService`` lazily loads/creates the seed only when ``sealed`` mode builds
     ``ring`` — ``plain`` mode never mints a key, never creates ``edge_identity.key``,
     keeps ``ring_created is False``, and omits ``"ring"`` from ``status()``.
  3. Across restarts and repeated ``kdna-work-home ready`` calls, the desktop keeps
     the exact same ``identity_fingerprint`` while minting fresh memory-only X25519
     epoch keys signed by that stable identity.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

from coworker.devices import DeviceRegistry
from coworker.edge.identity_store import (
    IDENTITY_KEY_FILENAME,
    IDENTITY_SEED_BYTES,
    load_or_create_identity_seed,
    read_identity_seed,
    rotate_identity_seed,
)
from coworker.edge.keys import (
    EdgeKeyError,
    desktop_identity_fingerprint,
    identity_public_of,
    verify_binding,
)
from coworker.edge.mode import EDGE_MODE_ENV, EDGE_MODE_PLAIN, EDGE_MODE_SEALED
from coworker.edge.service import EdgeService
from coworker.home import cli as home_cli
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager


class _NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


def test_identity_store_creates_0600_seed_and_is_idempotent(tmp_path: Path) -> None:
    key_path = tmp_path / "state" / IDENTITY_KEY_FILENAME
    assert read_identity_seed(key_path) is None

    first = load_or_create_identity_seed(key_path)
    assert len(first) == IDENTITY_SEED_BYTES
    assert key_path.is_file()
    assert key_path.stat().st_size == IDENTITY_SEED_BYTES
    if sys.platform != "win32":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600

    second = load_or_create_identity_seed(key_path)
    assert second == first
    assert read_identity_seed(key_path) == first


def test_identity_store_concurrent_first_creation_converges(tmp_path: Path) -> None:
    key_path = tmp_path / "race" / IDENTITY_KEY_FILENAME
    barrier = threading.Barrier(8)
    results: list[bytes] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            barrier.wait()
            seed = load_or_create_identity_seed(key_path)
            with lock:
                results.append(seed)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, errors
    assert len(results) == 8
    assert len(set(results)) == 1
    assert key_path.read_bytes() == results[0]


def test_identity_store_rotate_replaces_seed_atomically(tmp_path: Path) -> None:
    key_path = tmp_path / IDENTITY_KEY_FILENAME
    old_seed = load_or_create_identity_seed(key_path)
    new_seed = rotate_identity_seed(key_path)
    assert len(new_seed) == IDENTITY_SEED_BYTES
    assert new_seed != old_seed
    assert load_or_create_identity_seed(key_path) == new_seed
    if sys.platform != "win32":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert desktop_identity_fingerprint(identity_public_of(old_seed)) != (
        desktop_identity_fingerprint(identity_public_of(new_seed))
    )


def test_identity_store_refuses_corrupt_or_symlink_without_overwriting(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.key"
    corrupt.write_bytes(b"short-seed")
    with pytest.raises(EdgeKeyError) as exc:
        load_or_create_identity_seed(corrupt)
    assert exc.value.code == "edge_identity_invalid"
    assert "short-seed" not in str(exc.value)
    assert corrupt.read_bytes() == b"short-seed"

    real_file = tmp_path / "real.key"
    real_file.write_bytes(os.urandom(32))
    link = tmp_path / "link.key"
    link.symlink_to(real_file)
    with pytest.raises(EdgeKeyError) as link_exc:
        load_or_create_identity_seed(link)
    assert link_exc.value.code == "edge_identity_invalid"


def test_plain_mode_never_creates_identity_file_or_ring(tmp_path: Path) -> None:
    registry = DeviceRegistry(tmp_path / "devices.json")
    service = EdgeService(registry=registry, mode=EDGE_MODE_PLAIN)
    assert service.enabled is False
    assert service.ring_created is False
    assert service.fingerprint() == ""
    assert "ring" not in service.status()
    assert service.rotate_identity() == ""
    assert not (tmp_path / IDENTITY_KEY_FILENAME).exists()


def test_sealed_service_persists_identity_fingerprint_while_epoch_stays_memory_only(tmp_path: Path) -> None:
    registry_1 = DeviceRegistry(tmp_path / "devices.json")
    service_1 = EdgeService(registry=registry_1, mode=EDGE_MODE_SEALED)
    # Lazy construction: __init__ does not mint ring or write disk yet.
    assert service_1.ring_created is False
    assert not (tmp_path / IDENTITY_KEY_FILENAME).exists()

    fp_1 = service_1.fingerprint()
    epoch_1 = service_1.ring.primary.epoch
    epoch_1_ikm = service_1.ring.primary.ikm
    id_pub_1 = service_1.ring.identity_public
    assert fp_1
    assert service_1.ring_created is True

    key_path = tmp_path / IDENTITY_KEY_FILENAME
    assert key_path.is_file()
    raw_disk = key_path.read_bytes()
    assert len(raw_disk) == IDENTITY_SEED_BYTES
    # Epoch X25519 key material is strictly memory-only and never touches disk.
    assert epoch_1_ikm not in raw_disk
    assert epoch_1.encode("utf-8") not in raw_disk

    # Simulated desktop restart: fresh registry + fresh EdgeService over the same state dir.
    registry_2 = DeviceRegistry(tmp_path / "devices.json")
    service_2 = EdgeService(registry=registry_2, mode=EDGE_MODE_SEALED)
    fp_2 = service_2.fingerprint()
    epoch_2 = service_2.ring.primary.epoch
    assert fp_2 == fp_1
    assert service_2.ring.identity_public == id_pub_1
    assert epoch_2 != epoch_1
    # New in-memory epoch is validly signed by the exact same pinned Ed25519 identity.
    assert verify_binding(
        id_pub_1,
        epoch=epoch_2,
        dh_public=service_2.ring.primary.public,
        signature=service_2.ring.primary.signature,
    )

    # Explicit identity rotation produces a new persistent fingerprint.
    fp_3 = service_2.rotate_identity()
    assert fp_3 and fp_3 != fp_1
    service_3 = EdgeService(registry=DeviceRegistry(tmp_path / "devices.json"), mode=EDGE_MODE_SEALED)
    assert service_3.fingerprint() == fp_3


def test_home_ready_and_session_manager_share_stable_identity_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv(EDGE_MODE_ENV, EDGE_MODE_SEALED)

    def _run_ready() -> dict:
        args = argparse.Namespace(state_dir=str(state), json=True)
        rc = home_cli.command_ready(args)
        assert rc == home_cli.EXIT_OK
        captured = capsys.readouterr()
        return json.loads(captured.out)

    ready_1 = _run_ready()
    ready_2 = _run_ready()
    assert ready_1["sealed"] is True
    assert ready_1["fingerprint"]
    assert ready_1["fingerprint"] == ready_2["fingerprint"]
    assert ready_1["edge"]["ring"]["identity_fingerprint"] == ready_1["fingerprint"]
    assert ready_2["edge"]["ring"]["identity_fingerprint"] == ready_1["fingerprint"]

    # Running SessionManager and a restarted SessionManager both report the exact same fingerprint.
    manager_1 = SessionManager(data_dir=state, provider=_NoTurnsProvider())
    assert manager_1.edge.fingerprint() == ready_1["fingerprint"]
    assert manager_1.edge.status()["ring"]["identity_fingerprint"] == ready_1["fingerprint"]

    manager_2 = SessionManager(data_dir=state, provider=_NoTurnsProvider())
    assert manager_2.edge.fingerprint() == ready_1["fingerprint"]
    assert manager_2.edge.status()["ring"]["identity_fingerprint"] == ready_1["fingerprint"]


def test_home_ready_plain_mode_leaves_no_identity_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = tmp_path / "plain-state"
    state.mkdir()
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv(EDGE_MODE_ENV, EDGE_MODE_PLAIN)

    args = argparse.Namespace(state_dir=str(state), json=True)
    rc = home_cli.command_ready(args)
    assert rc == home_cli.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["sealed"] is False
    assert payload["fingerprint"] == ""
    assert "ring" not in payload["edge"]
    assert not (state / IDENTITY_KEY_FILENAME).exists()


# --------------------------------------------------------------------------- #
# Adversarial hardening regressions (E4-P1-2 & E4-P2-2)
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink/mode semantics required")
def test_identity_store_refuses_parent_and_ancestor_symlinks_without_chmod_or_write(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside-target"
    outside.mkdir(mode=0o755)
    os.chmod(outside, 0o755)
    before_mode = stat.S_IMODE(outside.stat().st_mode)

    # 1. Direct parent directory is a symlink -> must refuse without writing or chmodding outside.
    sym_parent = tmp_path / "state-link"
    sym_parent.symlink_to(outside)
    key_via_parent_link = sym_parent / IDENTITY_KEY_FILENAME

    for fn in (read_identity_seed, load_or_create_identity_seed, rotate_identity_seed):
        with pytest.raises(EdgeKeyError) as exc:
            fn(key_via_parent_link)
        assert exc.value.code == "edge_identity_invalid"

    assert list(outside.iterdir()) == []
    assert stat.S_IMODE(outside.stat().st_mode) == before_mode

    # 2. Ancestor directory is a symlink with non-existent nested child -> must refuse before mkdir.
    nested_key = sym_parent / "deep" / "sub" / IDENTITY_KEY_FILENAME
    for fn in (read_identity_seed, load_or_create_identity_seed, rotate_identity_seed):
        with pytest.raises(EdgeKeyError) as exc:
            fn(nested_key)
        assert exc.value.code == "edge_identity_invalid"
    assert not (outside / "deep").exists()
    assert stat.S_IMODE(outside.stat().st_mode) == before_mode

    # 3. Broken symlink parent -> must refuse cleanly.
    broken_parent = tmp_path / "broken-state-link"
    broken_parent.symlink_to(tmp_path / "does-not-exist")
    for fn in (read_identity_seed, load_or_create_identity_seed, rotate_identity_seed):
        with pytest.raises(EdgeKeyError) as exc:
            fn(broken_parent / IDENTITY_KEY_FILENAME)
        assert exc.value.code == "edge_identity_invalid"


@pytest.mark.skipif(os.name != "posix", reason="POSIX mkfifo/O_NONBLOCK semantics required")
def test_identity_store_refuses_fifo_without_blocking(tmp_path: Path) -> None:
    state = tmp_path / "fifo-state"
    state.mkdir()
    fifo = state / IDENTITY_KEY_FILENAME
    os.mkfifo(fifo)

    for fn in (read_identity_seed, load_or_create_identity_seed, rotate_identity_seed):
        t0 = time.monotonic()
        with pytest.raises(EdgeKeyError) as exc:
            fn(fifo)
        elapsed = time.monotonic() - t0
        assert exc.value.code == "edge_identity_invalid"
        assert elapsed < 2.0, f"{fn.__name__} blocked on FIFO for {elapsed:.2f}s"

    # FIFO was not silently overwritten.
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permission bits required")
@pytest.mark.parametrize("bad_mode", [0o644, 0o640, 0o604, 0o666])
def test_identity_store_refuses_overly_permissive_existing_key(
    tmp_path: Path, bad_mode: int
) -> None:
    key_path = tmp_path / "perm-state" / IDENTITY_KEY_FILENAME
    key_path.parent.mkdir(mode=0o700)
    secret_seed = b"S" * IDENTITY_SEED_BYTES
    key_path.write_bytes(secret_seed)
    os.chmod(key_path, bad_mode)

    for fn in (read_identity_seed, load_or_create_identity_seed):
        with pytest.raises(EdgeKeyError) as exc:
            fn(key_path)
        assert exc.value.code == "edge_identity_invalid"
        assert "SSSSSSSS" not in str(exc.value)

    # Tightening to 0o600 restores loading without overwriting.
    os.chmod(key_path, 0o600)
    assert read_identity_seed(key_path) == secret_seed
    assert load_or_create_identity_seed(key_path) == secret_seed


@pytest.mark.skipif(os.name != "posix", reason="POSIX dir_fd/link fallback test")
def test_identity_store_os_link_fallback_cleans_temp_on_all_error_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno as _errno

    def _no_hardlinks(*_args, **_kwargs):
        raise OSError(_errno.ENOTSUP, "hard links unsupported")

    monkeypatch.setattr(os, "link", _no_hardlinks)

    # A. Normal fallback succeeds with 0o600 and zero temp file residue.
    dir_ok = tmp_path / "fb-ok"
    key_ok = dir_ok / IDENTITY_KEY_FILENAME
    seed = load_or_create_identity_seed(key_ok)
    assert len(seed) == IDENTITY_SEED_BYTES
    assert stat.S_IMODE(key_ok.stat().st_mode) == 0o600
    assert [p.name for p in dir_ok.iterdir()] == [IDENTITY_KEY_FILENAME]

    # B. Fallback os.write fails mid-write -> BOTH temp file and partial target are cleaned up.
    dir_fail = tmp_path / "fb-write-fail"
    key_fail = dir_fail / IDENTITY_KEY_FILENAME
    real_write = os.write
    write_calls = {"n": 0}

    def _fail_second_write(fd: int, data: bytes):
        write_calls["n"] += 1
        if write_calls["n"] == 2:
            raise OSError(_errno.ENOSPC, "simulated disk full")
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", _fail_second_write)
    with pytest.raises(OSError):
        load_or_create_identity_seed(key_fail)
    assert list(dir_fail.iterdir()) == [], f"leftover files: {list(dir_fail.iterdir())}"

    # C. Fallback races with an already-created valid 0o600 file -> converges with zero residue.
    monkeypatch.setattr(os, "write", real_write)
    dir_race = tmp_path / "fb-race"
    key_race = dir_race / IDENTITY_KEY_FILENAME
    winner = os.urandom(IDENTITY_SEED_BYTES)

    def _link_creates_winner_then_fails(*_args, **_kwargs):
        fd = os.open(str(key_race), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, winner)
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        raise OSError(_errno.ENOTSUP, "hard links unsupported")

    monkeypatch.setattr(os, "link", _link_creates_winner_then_fails)
    converged = load_or_create_identity_seed(key_race)
    assert converged == winner
    assert [p.name for p in dir_race.iterdir()] == [IDENTITY_KEY_FILENAME]
