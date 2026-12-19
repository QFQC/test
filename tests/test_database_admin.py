import hashlib
import sqlite3
from pathlib import Path

import pytest

import database_admin
from database_admin import (
    backup_database,
    restore_database,
    verify_backup_manifest,
    verify_database,
)


def write_manifest(path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_bytes(
        f"{digest}  {path.name}\n".encode("ascii")
    )

def make_database(path, value):
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS sample (value INTEGER NOT NULL)"
        )
        connection.execute("DELETE FROM sample")
        connection.execute("INSERT INTO sample(value) VALUES (?)", (value,))
        connection.commit()
    finally:
        connection.close()


def read_value(path):
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT value FROM sample").fetchone()[0]
    finally:
        connection.close()


def test_backup_is_consistent_and_verifiable_with_wal(tmp_path):
    source = tmp_path / "source.db"
    connection = sqlite3.connect(source)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE sample (value INTEGER NOT NULL)")
        connection.execute("INSERT INTO sample(value) VALUES (73)")
        connection.commit()
    finally:
        connection.close()

    backup = backup_database(source)
    assert backup.is_file()
    assert verify_database(backup)["integrity"] == "ok"
    assert read_value(backup) == 73
    manifest = backup.with_name(backup.name + ".sha256")
    assert manifest.is_file()
    assert manifest.read_bytes().endswith(b"\n")
    assert b"\\\n" not in manifest.read_bytes()
    manifest_result = database_admin.verify_backup_manifest(backup)
    assert manifest_result["verified"] is True
    assert manifest_result["sha256"] == hashlib.sha256(
        backup.read_bytes()
    ).hexdigest()


@pytest.mark.parametrize("explicit_destination", [False, True])
def test_backup_rejects_symlink_destination_directory(
    tmp_path, explicit_destination
):
    source = tmp_path / "source.db"
    make_database(source, 17)
    real_destination = tmp_path / "real-backups"
    real_destination.mkdir()
    if explicit_destination:
        destination = tmp_path / "linked-backups"
    else:
        destination = source.parent / "backups"
    try:
        destination.symlink_to(real_destination, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable")

    with pytest.raises(RuntimeError, match="备份目标目录不能是符号链接"):
        if explicit_destination:
            backup_database(source, destination)
        else:
            backup_database(source)

    assert not list(real_destination.iterdir())


def test_verify_backup_snapshot_checks_sqlite_integrity_on_pinned_copy(tmp_path):
    source = tmp_path / "source.db"
    make_database(source, 81)
    backup = backup_database(source)

    result = database_admin.verify_backup_snapshot(backup)

    assert result["manifest_valid"] is True
    assert result["sqlite_integrity"] == "ok"
    assert result["foreign_key_violations"] == 0


def test_verify_backup_snapshot_treats_sqlite_operational_error_as_unverified(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.db"
    make_database(source, 83)
    backup = backup_database(source)

    def fail_with_io_error(path):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(database_admin, "verify_database", fail_with_io_error)

    result = database_admin.verify_backup_snapshot(backup)

    assert result["manifest_valid"] is True
    assert result["sqlite_integrity"] is None
    assert result["reason"] == "snapshot_verification_failed"
    assert result["sqlite_exception_type"] == "OperationalError"


def test_verify_backup_snapshot_classifies_malformed_sqlite_as_corrupt(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.db"
    make_database(source, 84)
    backup = backup_database(source)

    def fail_with_malformed_database(path):
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(
        database_admin, "verify_database", fail_with_malformed_database
    )

    result = database_admin.verify_backup_snapshot(backup)

    assert result["manifest_valid"] is True
    assert result["sqlite_integrity"] == "failed"
    assert result["reason"] == "snapshot_verification_failed"
    assert result["sqlite_exception_type"] == "DatabaseError"


def test_verify_backup_snapshot_rejects_source_replacement_after_manifest_check(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.db"
    make_database(source, 82)
    backup = backup_database(source)
    replacement = tmp_path / "replacement.db"
    replacement.write_bytes(b"replacement after manifest verification")
    original_stage = database_admin._stage_verified_backup

    def replace_before_staging(path, manifest_result, staging_directory):
        replacement.replace(path)
        return original_stage(path, manifest_result, staging_directory)

    monkeypatch.setattr(
        database_admin, "_stage_verified_backup", replace_before_staging
    )

    result = database_admin.verify_backup_snapshot(backup)

    assert result["manifest_valid"] is True
    assert result["sqlite_integrity"] == "failed"
    assert result["reason"] == "snapshot_verification_failed"
    assert result["sqlite_exception_type"] == "RuntimeError"


def test_backup_refuses_missing_database(tmp_path):
    with pytest.raises(FileNotFoundError):
        backup_database(tmp_path / "missing.db")


def test_restore_requires_explicit_confirmation(tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 1)
    make_database(target, 2)

    with pytest.raises(ValueError, match="显式"):
        restore_database(backup, target)

    assert read_value(target) == 2


def test_restore_preserves_pre_restore_recovery_point(tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)

    recovery_point = restore_database(backup, target, confirm=True)

    assert recovery_point.is_file()
    assert read_value(recovery_point) == 20
    assert read_value(target) == 10
    assert verify_database(target)["integrity"] == "ok"


def test_restore_refuses_nonempty_wal(tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)
    original_bytes = target.read_bytes()
    (tmp_path / "target.db-wal").write_bytes(b"active wal")

    with pytest.raises(RuntimeError, match="WAL"):
        restore_database(backup, target, confirm=True)

    assert target.read_bytes() == original_bytes


def test_restore_refuses_nonempty_rollback_journal(tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)
    original_bytes = target.read_bytes()
    (tmp_path / "target.db-journal").write_bytes(b"active rollback journal")

    with pytest.raises(RuntimeError, match="rollback journal"):
        restore_database(backup, target, confirm=True)

    assert target.read_bytes() == original_bytes



def test_restore_rejects_backup_without_manifest_by_default(tmp_path):
    backup = tmp_path / "legacy.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    make_database(target, 20)

    with pytest.raises(RuntimeError, match="缺少 SHA-256"):
        restore_database(backup, target, confirm=True)

    assert read_value(target) == 20


def test_restore_requires_explicit_opt_in_for_legacy_backup(tmp_path):
    backup = tmp_path / "legacy.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    make_database(target, 20)

    restore_database(
        backup,
        target,
        confirm=True,
        allow_legacy_unverified=True,
    )

    assert read_value(target) == 10

def test_restore_refuses_invalid_backup(tmp_path):
    backup = tmp_path / "invalid.db"
    target = tmp_path / "target.db"
    backup.write_bytes(b"not a sqlite database")
    write_manifest(backup)
    make_database(target, 20)

    with pytest.raises(sqlite3.DatabaseError):
        restore_database(backup, target, confirm=True)

    assert read_value(target) == 20



def test_restore_verifies_exported_sha256_manifest(tmp_path):
    backup = tmp_path / "exported.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    make_database(target, 20)

    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = backup.with_name(backup.name + ".sha256")
    manifest.write_text(f"{digest}  {backup.name}\n", encoding="ascii")

    recovery_point = restore_database(backup, target, confirm=True)

    assert recovery_point.is_file()
    assert read_value(target) == 10


def test_backup_preserves_unmanifested_orphan_when_manifest_publication_fails(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.db"
    make_database(source, 7)
    backup_dir = tmp_path / "backups"

    original_link = database_admin.os.link

    def fail_manifest_link(source_path, destination_path, *args, **kwargs):
        if str(destination_path).endswith(".sha256"):
            raise OSError("simulated manifest publication failure")
        return original_link(source_path, destination_path, *args, **kwargs)

    monkeypatch.setattr(database_admin.os, "link", fail_manifest_link)
    with pytest.raises(OSError, match="manifest publication failure"):
        backup_database(source, backup_dir)

    artifacts = list(backup_dir.iterdir())
    assert len(artifacts) == 1
    orphan = artifacts[0]
    assert orphan.suffix == ".db"
    assert database_admin.verify_database(orphan)["integrity"] == "ok"
    assert database_admin.verify_backup_manifest(orphan) is None
    assert not orphan.with_name(orphan.name + ".sha256").exists()


def test_verify_backup_manifest_rejects_multiple_filename_markers(tmp_path):
    backup = tmp_path / "backup.db"
    make_database(backup, 1)
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = backup.with_name(backup.name + ".sha256")
    manifest.write_text(f"{digest}  **{backup.name}\n", encoding="ascii")

    with pytest.raises(RuntimeError, match="格式无效"):
        verify_backup_manifest(backup)


def test_restore_rejects_backup_with_mismatched_sha256_manifest(tmp_path):
    backup = tmp_path / "tampered.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    make_database(target, 20)

    manifest = backup.with_name(backup.name + ".sha256")
    manifest.write_text(f"{'0' * 64}  {backup.name}\n", encoding="ascii")

    with pytest.raises(RuntimeError, match="SHA-256"):
        restore_database(backup, target, confirm=True)

    assert read_value(target) == 20


def test_restore_rejects_malformed_sha256_manifest(tmp_path):
    backup = tmp_path / "malformed.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    make_database(target, 20)

    manifest = backup.with_name(backup.name + ".sha256")
    manifest.write_text("not-a-checksum\n", encoding="ascii")

    with pytest.raises(RuntimeError, match="格式无效"):
        restore_database(backup, target, confirm=True)

    assert read_value(target) == 20



def test_backup_does_not_publish_or_leave_artifacts_when_verification_fails(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.db"
    make_database(source, 42)
    backup_dir = tmp_path / "backups"

    def reject_verification(_path):
        raise RuntimeError("simulated foreign-key verification failure")

    monkeypatch.setattr(database_admin, "verify_database", reject_verification)
    with pytest.raises(RuntimeError, match="verification failure"):
        backup_database(source, backup_dir)

    assert not list(backup_dir.iterdir())



def test_backup_fsyncs_published_directory_entries(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    make_database(source, 11)
    calls = []
    monkeypatch.setattr(
        database_admin, "_fsync_directory",
        lambda directory: calls.append(Path(directory)),
    )

    backup = backup_database(source)

    assert backup.is_file()
    assert calls == [backup.parent]


def test_restore_fsyncs_target_directory_after_atomic_replace(tmp_path, monkeypatch):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 12)
    write_manifest(backup)
    make_database(target, 13)
    calls = []
    monkeypatch.setattr(
        database_admin, "_fsync_directory",
        lambda directory: calls.append(Path(directory)),
    )

    restore_database(backup, target, confirm=True)

    assert read_value(target) == 12
    # Restoring first creates a recovery backup, which fsyncs its own
    # directory before the restored target directory is fsynced.
    assert calls == [target.parent / "backups", target.parent]



def test_backup_database_and_manifest_permissions_are_owner_only_on_posix(tmp_path):
    import os
    import stat

    if os.name == "nt":
        pytest.skip("POSIX permission bits are not enforced on Windows")

    source = tmp_path / "source.db"
    make_database(source, 99)
    backup = backup_database(source)

    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    manifest = backup.with_name(backup.name + ".sha256")
    assert stat.S_IMODE(manifest.stat().st_mode) == 0o600



def test_verify_backup_manifest_rejects_dangling_manifest_symlink(tmp_path):
    import os

    if not hasattr(os, "symlink"):
        pytest.skip("symlinks are unavailable")
    backup = tmp_path / "backup.db"
    make_database(backup, 1)
    manifest = backup.with_name(backup.name + ".sha256")
    try:
        manifest.symlink_to(tmp_path / "missing-external-manifest.sha256")
    except OSError:
        pytest.skip("symlinks are unavailable")
    with pytest.raises(RuntimeError, match="不能是符号链接"):
        verify_backup_manifest(backup)


def test_restore_rejects_symlinked_backup_manifest(tmp_path):
    import os

    if not hasattr(os, "symlink"):
        pytest.skip("symbolic links are unavailable")

    source = tmp_path / "source.db"
    make_database(source, 100)
    backup = backup_database(source)
    manifest = backup.with_name(backup.name + ".sha256")
    original = manifest.read_text(encoding="ascii")
    external = tmp_path / "external.sha256"
    external.write_text(original, encoding="ascii")
    manifest.unlink()

    try:
        manifest.symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic link creation is not permitted")

    with pytest.raises(RuntimeError, match="不能是符号链接"):
        verify_backup_manifest(backup)


def test_rehearse_restore_uses_and_removes_isolated_copy_without_touching_source(tmp_path):
    backup = tmp_path / "recovery.db"
    rehearsal_dir = tmp_path / "rehearsals"
    make_database(backup, 314)
    write_manifest(backup)
    original_bytes = backup.read_bytes()

    result = database_admin.rehearse_restore(backup, rehearsal_dir)

    assert result == {
        "status": "passed",
        "source_logical_sha256": database_admin._logical_database_sha256(backup),
        "rehearsal_logical_sha256": database_admin._logical_database_sha256(backup),
        "source_integrity": "ok",
        "rehearsal_integrity": "ok",
        "foreign_key_violations": 0,
        "rehearsal_copy_removed": True,
    }
    assert backup.read_bytes() == original_bytes
    assert list(rehearsal_dir.iterdir()) == []


def test_rehearse_restore_requires_manifest_and_leaves_no_artifacts(tmp_path):
    backup = tmp_path / "legacy.db"
    rehearsal_dir = tmp_path / "rehearsals"
    make_database(backup, 7)

    with pytest.raises(RuntimeError, match="SHA-256"):
        database_admin.rehearse_restore(backup, rehearsal_dir)

    assert not rehearsal_dir.exists()


def test_rehearse_restore_rejects_corrupt_manifest(tmp_path):
    backup = tmp_path / "corrupt.db"
    make_database(backup, 8)
    backup.with_name(backup.name + ".sha256").write_text(
        f"{'0' * 64}  {backup.name}\n", encoding="ascii"
    )

    with pytest.raises(RuntimeError, match="SHA-256"):
        database_admin.rehearse_restore(backup, tmp_path / "rehearsals")

    assert not (tmp_path / "rehearsals").exists()


def test_restore_rejects_symlinked_backup_and_target(tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)
    backup_link = tmp_path / "backup-link.db"
    target_link = tmp_path / "target-link.db"
    try:
        backup_link.symlink_to(backup)
        target_link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")

    with pytest.raises(ValueError, match="符号链接"):
        restore_database(backup_link, target, confirm=True)
    with pytest.raises(ValueError, match="符号链接"):
        restore_database(backup, target_link, confirm=True)

    assert read_value(target) == 20
    assert backup.is_file()


def test_verify_backup_manifest_rejects_symlinked_backup(tmp_path):
    backup = tmp_path / "backup.db"
    make_database(backup, 10)
    write_manifest(backup)
    backup_link = tmp_path / "backup-link.db"
    try:
        backup_link.symlink_to(backup)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")

    with pytest.raises(RuntimeError, match="符号链接"):
        verify_backup_manifest(backup_link)


@pytest.mark.parametrize(
    "sidecar_name", ["target.db-wal", "target.db-shm", "target.db-journal"]
)
@pytest.mark.parametrize("dangling", [False, True])
def test_restore_rejects_sidecar_symlinks_even_when_empty_or_dangling(
    tmp_path, sidecar_name, dangling
):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)
    original_bytes = target.read_bytes()

    sidecar = tmp_path / sidecar_name
    external = (
        tmp_path / f"missing-{sidecar_name}"
        if dangling
        else tmp_path / f"external-{sidecar_name}"
    )
    if not dangling:
        external.write_bytes(b"")
    try:
        sidecar.symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    expected = (
        "WAL"
        if sidecar_name.endswith("-wal")
        else "共享内存"
        if sidecar_name.endswith("-shm")
        else "rollback journal"
    )
    with pytest.raises(RuntimeError, match=expected):
        restore_database(backup, target, confirm=True)

    assert target.read_bytes() == original_bytes
    assert sidecar.is_symlink()


def test_restore_refuses_nonempty_wal_shared_memory_file(tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)
    original_bytes = target.read_bytes()
    shm_path = tmp_path / "target.db-shm"
    shm_path.write_bytes(b"active shared memory state")

    with pytest.raises(RuntimeError, match="共享内存"):
        restore_database(backup, target, confirm=True)

    assert target.read_bytes() == original_bytes
    assert shm_path.read_bytes() == b"active shared memory state"


def test_verify_database_rejects_symlink_input(tmp_path):
    source = tmp_path / "source.db"
    make_database(source, 55)
    link = tmp_path / "linked.db"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    with pytest.raises(RuntimeError, match="符号链接"):
        verify_database(link)

    assert read_value(source) == 55


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="FIFOs require POSIX")
@pytest.mark.parametrize(
    "sidecar_name",
    ["target.db-wal", "target.db-shm", "target.db-journal"],
)
def test_restore_rejects_special_file_sidecars(tmp_path, sidecar_name):
    import os

    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 10)
    write_manifest(backup)
    make_database(target, 20)
    original_bytes = target.read_bytes()
    sidecar = tmp_path / sidecar_name
    os.mkfifo(sidecar)

    with pytest.raises(RuntimeError, match="非普通文件"):
        restore_database(backup, target, confirm=True)

    assert target.read_bytes() == original_bytes
    assert sidecar.exists()



@pytest.mark.skipif(not hasattr(__import__("os"), "link"), reason="hard links unavailable")
@pytest.mark.parametrize("artifact", ["backup", "manifest"])
def test_restore_manifest_verification_rejects_hard_link_aliases(
    tmp_path, artifact
):
    import os

    backup = tmp_path / "recovery.db"
    make_database(backup, 808)
    write_manifest(backup)
    manifest = backup.with_name(backup.name + ".sha256")
    candidate = backup if artifact == "backup" else manifest
    external = tmp_path / f"external-{artifact}"
    try:
        os.link(candidate, external)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"hard links unavailable: {exc}")

    with pytest.raises(RuntimeError, match="硬链接"):
        verify_backup_manifest(backup)

    assert candidate.stat().st_ino == external.stat().st_ino
    assert candidate.stat().st_nlink == 2


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="FIFOs require POSIX")
@pytest.mark.parametrize("artifact", ["backup", "manifest"])
def test_restore_manifest_verification_rejects_fifo_without_blocking(
    tmp_path, artifact
):
    import os

    backup = tmp_path / "recovery.db"
    make_database(backup, 809)
    write_manifest(backup)
    manifest = backup.with_name(backup.name + ".sha256")
    candidate = backup if artifact == "backup" else manifest
    candidate.unlink()
    os.mkfifo(candidate)

    with pytest.raises(RuntimeError):
        verify_backup_manifest(backup)

    assert candidate.exists()


def test_restore_uses_the_exact_snapshot_verified_before_source_path_swap(
    monkeypatch, tmp_path
):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    replacement = tmp_path / "replacement.db"
    make_database(backup, 73)
    make_database(target, 11)
    make_database(replacement, 88)
    write_manifest(backup)

    original_online_copy = database_admin._online_copy
    swapped = False

    def swap_source_after_staging(source_path, destination_path):
        nonlocal swapped
        if Path(source_path).name == "verified-source.db" and not swapped:
            backup.unlink()
            replacement.replace(backup)
            swapped = True
        return original_online_copy(source_path, destination_path)

    monkeypatch.setattr(database_admin, "_online_copy", swap_source_after_staging)

    restore_database(backup, target, confirm=True)

    assert swapped is True
    assert read_value(target) == 73
    assert read_value(backup) == 88


def test_restore_rejects_source_path_swap_between_manifest_check_and_staging(
    monkeypatch, tmp_path
):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    replacement = tmp_path / "replacement.db"
    make_database(backup, 73)
    make_database(target, 11)
    make_database(replacement, 88)
    write_manifest(backup)

    original_verify_manifest = database_admin.verify_backup_manifest

    def verify_then_swap(path):
        result = original_verify_manifest(path)
        backup.unlink()
        replacement.replace(backup)
        return result

    monkeypatch.setattr(
        database_admin, "verify_backup_manifest", verify_then_swap
    )

    with pytest.raises(RuntimeError, match="备份文件在校验后发生变化"):
        restore_database(backup, target, confirm=True)

    assert read_value(target) == 11
    assert read_value(backup) == 88


def test_restore_uses_private_destination_staging_directory(monkeypatch, tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 73)
    make_database(target, 11)
    write_manifest(backup)

    original_online_copy = database_admin._online_copy
    observed = {}

    def inspect_destination(source_path, destination_path):
        if Path(destination_path).name == "restored.db":
            observed["parent"] = Path(destination_path).parent
            observed["name"] = Path(destination_path).name
            assert observed["parent"].name.startswith(".stock1-restore-target-")
            assert not Path(str(target) + ".restore.tmp").exists()
        return original_online_copy(source_path, destination_path)

    monkeypatch.setattr(database_admin, "_online_copy", inspect_destination)
    restore_database(backup, target, confirm=True)

    assert read_value(target) == 73
    assert not observed["parent"].exists()


def test_rehearse_restore_uses_pinned_snapshot_after_source_path_swap(
    monkeypatch, tmp_path
):
    backup = tmp_path / "backup.db"
    replacement = tmp_path / "replacement.db"
    make_database(backup, 73)
    make_database(replacement, 88)
    write_manifest(backup)
    expected_digest = database_admin._logical_database_sha256(backup)

    original_online_copy = database_admin._online_copy
    swapped = False

    def swap_after_staging(source_path, destination_path):
        nonlocal swapped
        if Path(source_path).name == "verified-source.db" and not swapped:
            backup.unlink()
            replacement.replace(backup)
            swapped = True
        return original_online_copy(source_path, destination_path)

    monkeypatch.setattr(database_admin, "_online_copy", swap_after_staging)
    result = database_admin.rehearse_restore(backup, tmp_path / "rehearsals")

    assert swapped is True
    assert result["status"] == "passed"
    assert result["source_logical_sha256"] == expected_digest
    assert read_value(backup) == 88


def test_backup_uses_private_artifact_staging_directory(monkeypatch, tmp_path):
    source = tmp_path / "source.db"
    destination_dir = tmp_path / "backups"
    make_database(source, 73)

    original_online_copy = database_admin._online_copy
    observed = {}

    def inspect_staging(source_path, destination_path):
        destination_path = Path(destination_path)
        observed["parent"] = destination_path.parent
        assert observed["parent"].name.startswith(".stock1-backup-stage-")
        assert observed["parent"].parent == destination_dir
        assert destination_path.name.endswith(".db")
        return original_online_copy(source_path, destination_path)

    monkeypatch.setattr(database_admin, "_online_copy", inspect_staging)
    backup = backup_database(source, destination_dir)

    assert verify_backup_manifest(backup)["verified"] is True
    assert verify_database(backup)["integrity"] == "ok"
    assert backup.stat().st_nlink == 1
    assert Path(str(backup) + ".sha256").stat().st_nlink == 1
    assert not observed["parent"].exists()


def test_backup_writes_manifest_with_one_real_trailing_newline(tmp_path):
    source = tmp_path / "source.db"
    destination_dir = tmp_path / "backups"
    make_database(source, 73)

    backup = backup_database(source, destination_dir)
    manifest = Path(str(backup) + ".sha256")
    raw = manifest.read_bytes()

    assert raw.endswith(b"\n")
    assert raw.count(b"\n") == 1
    assert b"\n" not in raw[:-1]
    assert verify_backup_manifest(backup)["verified"] is True


def test_backup_database_rejects_symlink_source(tmp_path):
    source = tmp_path / "source.db"
    link = tmp_path / "source-link.db"
    make_database(source, 123)
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    with pytest.raises(RuntimeError, match="备份源不能是符号链接"):
        backup_database(link, tmp_path / "backups")

    assert read_value(source) == 123
    assert not (tmp_path / "backups").exists()


def test_backup_refuses_timestamp_collision_without_overwriting_recovery_point(
    tmp_path, monkeypatch
):
    source = tmp_path / "source.db"
    make_database(source, 1)

    class FixedDateTime:
        @staticmethod
        def now():
            from datetime import datetime
            return datetime(2026, 12, 18, 12, 0, 0, 123456)

    monkeypatch.setattr(database_admin, "datetime", FixedDateTime)
    backup_dir = tmp_path / "backups"
    first = backup_database(source, backup_dir)
    original = first.read_bytes()
    manifest = first.with_name(first.name + ".sha256")
    original_manifest = manifest.read_bytes()

    make_database(source, 2)
    with pytest.raises(FileExistsError):
        backup_database(source, backup_dir)

    assert first.read_bytes() == original
    assert manifest.read_bytes() == original_manifest
    assert read_value(first) == 1


def test_restore_rechecks_sidecars_created_during_staging(monkeypatch, tmp_path):
    backup = tmp_path / "backup.db"
    target = tmp_path / "target.db"
    make_database(backup, 73)
    make_database(target, 11)
    write_manifest(backup)
    original_online_copy = database_admin._online_copy
    injected = False

    def create_sidecar_during_staging(source_path, destination_path):
        nonlocal injected
        original_online_copy(source_path, destination_path)
        if Path(source_path).name == "verified-source.db" and not injected:
            Path(str(target) + "-wal").write_bytes(b"late-arriving WAL")
            injected = True

    monkeypatch.setattr(
        database_admin, "_online_copy", create_sidecar_during_staging
    )

    with pytest.raises(RuntimeError, match="非空 WAL"):
        restore_database(backup, target, confirm=True)

    assert injected is True
    assert Path(str(target) + "-wal").read_bytes() == b"late-arriving WAL"
    assert read_value(target) == 11


@pytest.mark.parametrize("fail_on", [1, 2])
def test_backup_hardlink_publication_failure_fails_closed(
    tmp_path, monkeypatch, fail_on
):
    source = tmp_path / "source.db"
    backup_dir = tmp_path / "backups"
    make_database(source, 91)
    real_link = database_admin.os.link
    calls = 0

    def fail_selected_link(source_path, destination_path, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == fail_on:
            raise OSError("simulated hard-link publication failure")
        return real_link(source_path, destination_path, *args, **kwargs)

    monkeypatch.setattr(database_admin.os, "link", fail_selected_link)
    with pytest.raises(OSError, match="hard-link publication failure"):
        backup_database(source, backup_dir)

    artifacts = list(backup_dir.glob("source_backup_*.db"))
    manifests = list(backup_dir.glob("source_backup_*.db.sha256"))
    if fail_on == 1:
        assert artifacts == []
        assert manifests == []
    else:
        assert len(artifacts) == 1
        assert manifests == []
        assert verify_database(artifacts[0])["integrity"] == "ok"
        assert verify_backup_manifest(artifacts[0]) is None
    assert not list(backup_dir.glob(".stock1-backup-stage-*"))


def test_logical_database_hash_uses_newline_byte_delimiters(tmp_path):
    import hashlib

    database = tmp_path / "logical-hash.db"
    connection = sqlite3.connect(database)
    try:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO sample(value) VALUES (?)", ("alpha",))
        connection.execute("INSERT INTO sample(value) VALUES (?)", ("beta",))
        connection.commit()
    finally:
        connection.close()

    connection = sqlite3.connect(database)
    digest = hashlib.sha256()
    try:
        for statement in connection.iterdump():
            digest.update(statement.encode("utf-8"))
            digest.update(b"\n")
    finally:
        connection.close()

    assert database_admin._logical_database_sha256(database) == digest.hexdigest()
