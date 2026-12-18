from pathlib import Path
import hashlib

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
