from pathlib import Path
import hashlib

import pytest

from ashare.data.backup_manifest import verify_backup_manifest


def test_manifest_verification_accepts_exact_sha256_and_filename(tmp_path):
    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"sqlite snapshot")
    digest = hashlib.sha256(b"sqlite snapshot").hexdigest()
    manifest = Path(str(backup) + ".sha256")
    manifest.write_text(f"{digest}  {backup.name}\n", encoding="ascii")
    assert verify_backup_manifest(backup, manifest) == {
        "valid": True, "reason": None, "sha256": digest
    }


def test_manifest_verification_rejects_checksum_mismatch(tmp_path):
    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"changed")
    manifest = Path(str(backup) + ".sha256")
    manifest.write_text(f"{'0' * 64}  {backup.name}\n", encoding="ascii")
    result = verify_backup_manifest(backup, manifest)
    assert result["valid"] is False
    assert result["reason"] == "checksum_mismatch"


def test_manifest_verification_rejects_filename_binding_and_symlinks(tmp_path):
    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"content")
    manifest = Path(str(backup) + ".sha256")
    digest = hashlib.sha256(b"content").hexdigest()
    manifest.write_text(f"{digest}  other.db\n", encoding="ascii")
    assert verify_backup_manifest(backup, manifest)["reason"] == "manifest_format_invalid"


def test_manifest_verification_rejects_extra_lines_and_whitespace(tmp_path):
    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"sqlite snapshot")
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = Path(str(backup) + ".sha256")

    for malformed in (
        f"{digest}  {backup.name}  \n",
        f"{digest}  {backup.name}\n\n",
        f" {digest}  {backup.name}\n",
        f"{digest}   {backup.name}\n",
    ):
        manifest.write_text(malformed, encoding="ascii")
        result = verify_backup_manifest(backup, manifest)
        assert result["valid"] is False
        assert result["reason"] == "manifest_format_invalid"

def test_system_status_backup_metadata_detects_corrupt_export(tmp_path):
    from ashare.web import _latest_backup_export_status

    backup = tmp_path / "ashare_backup_20261218_020000_000001.db"
    backup.write_bytes(b"modified snapshot")
    manifest = Path(str(backup) + ".sha256")
    manifest.write_text(f"{'0' * 64}  {backup.name}\n", encoding="ascii")

    result = _latest_backup_export_status(tmp_path, "ashare", max_age_hours=36)

    assert result["available"] is True
    assert result["manifest_present"] is True
    assert result["manifest_valid"] is False
    assert result["freshness_status"] == "corrupt"


def test_backup_freshness_checks_newest_export_even_if_older_backup_is_valid(
    monkeypatch, tmp_path
):
    import hashlib
    import os
    import ashare.scheduler as scheduler

    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    monkeypatch.setenv("STOCK1_BACKUP_EXPORT_DIR", str(export_dir))
    monkeypatch.setenv("STOCK1_BACKUP_MAX_AGE_HOURS", "36")
    monkeypatch.setattr(scheduler, "_database_path", lambda: tmp_path / "ashare.db")
    monkeypatch.setattr(scheduler.time, "time", lambda: 2_000_000_000)

    older = export_dir / "ashare_backup_older.db"
    older.write_bytes(b"older verified backup")
    older.with_name(older.name + ".sha256").write_text(
        f"{hashlib.sha256(older.read_bytes()).hexdigest()}  {older.name}\n",
        encoding="ascii",
    )
    newer = export_dir / "ashare_backup_newer.db"
    newer.write_bytes(b"newer but corrupt backup")
    newer.with_name(newer.name + ".sha256").write_text(
        f"{'0' * 64}  {newer.name}\n", encoding="ascii"
    )
    os.utime(older, (1_999_999_000, 1_999_999_000))
    os.utime(newer, (1_999_999_900, 1_999_999_900))

    result = scheduler.check_backup_freshness()
    assert result["status"] == "corrupt"
    assert result["filename"] == newer.name
    assert result["manifest_valid"] is False


def test_manifest_verification_rejects_symlinked_backup(tmp_path):
    target = tmp_path / "real-snapshot.db"
    target.write_bytes(b"sqlite snapshot")
    link = tmp_path / "snapshot.db"
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    link.with_name(link.name + ".sha256").write_text(
        f"{digest}  {link.name}\\n", encoding="ascii"
    )

    result = verify_backup_manifest(link)
    assert result == {
        "valid": False,
        "reason": "backup_missing_or_unsafe",
        "sha256": None,
    }


def test_manifest_verification_rejects_symlinked_manifest(tmp_path):
    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"sqlite snapshot")
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    real_manifest = tmp_path / "real.sha256"
    real_manifest.write_text(
        f"{digest}  {backup.name}\n", encoding="ascii"
    )
    manifest_link = Path(str(backup) + ".sha256")
    try:
        manifest_link.symlink_to(real_manifest)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")

    result = verify_backup_manifest(backup, manifest_link)
    assert result == {
        "valid": False,
        "reason": "manifest_missing_or_unsafe",
        "sha256": None,
    }



@pytest.mark.skipif(not hasattr(__import__("os"), "link"), reason="hard links unavailable")
@pytest.mark.parametrize("artifact", ["backup", "manifest"])
def test_manifest_verification_rejects_hard_linked_artifacts_without_mutation(
    tmp_path, artifact
):
    import os

    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"sqlite snapshot")
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = Path(str(backup) + ".sha256")
    manifest.write_text(f"{digest}  {backup.name}\n", encoding="ascii")

    target = tmp_path / f"external-{artifact}"
    candidate = backup if artifact == "backup" else manifest
    try:
        os.link(candidate, target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"hard links unavailable: {exc}")

    before = candidate.read_bytes()
    result = verify_backup_manifest(backup, manifest)

    assert result["valid"] is False
    assert result["reason"] == (
        "backup_missing_or_unsafe" if artifact == "backup"
        else "manifest_missing_or_unsafe"
    )
    assert candidate.read_bytes() == before
    assert target.read_bytes() == before
    assert candidate.stat().st_ino == target.stat().st_ino
    assert candidate.stat().st_nlink == 2


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="FIFOs require POSIX")
@pytest.mark.parametrize("artifact", ["backup", "manifest"])
def test_manifest_verification_rejects_fifo_artifacts_without_blocking(
    tmp_path, artifact
):
    import os

    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"sqlite snapshot")
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = Path(str(backup) + ".sha256")
    manifest.write_text(f"{digest}  {backup.name}\n", encoding="ascii")
    candidate = backup if artifact == "backup" else manifest
    candidate.unlink()
    os.mkfifo(candidate)

    result = verify_backup_manifest(backup, manifest)

    assert result["valid"] is False
    assert result["reason"] == (
        "backup_missing_or_unsafe" if artifact == "backup"
        else "manifest_missing_or_unsafe"
    )
    assert candidate.exists()



@pytest.mark.skipif(not hasattr(__import__("os"), "symlink"), reason="symlinks unavailable")
@pytest.mark.parametrize("artifact", ["backup", "manifest"])
def test_manifest_verification_rejects_symlink_swap_during_open(
    monkeypatch, tmp_path, artifact
):
    import os
    from pathlib import Path

    backup = tmp_path / "snapshot.db"
    backup.write_bytes(b"sqlite snapshot")
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    manifest = Path(str(backup) + ".sha256")
    manifest.write_text(f"{digest}  {backup.name}\n", encoding="ascii")

    candidate = backup if artifact == "backup" else manifest
    external = tmp_path / f"external-{artifact}"
    external.write_bytes(candidate.read_bytes())
    external_before = external.read_bytes()
    original_open = os.open
    real_os = __import__("ashare.data.backup_manifest", fromlist=["os"]).os
    monkeypatch.delattr(real_os, "O_NOFOLLOW", raising=False)

    def raced_open(path, flags, mode=0o777):
        if Path(path) == candidate:
            candidate.unlink()
            candidate.symlink_to(external)
        return original_open(path, flags, mode)

    monkeypatch.setattr(real_os, "open", raced_open)
    result = verify_backup_manifest(backup, manifest)

    assert result["valid"] is False
    assert candidate.is_symlink()
    assert external.read_bytes() == external_before
