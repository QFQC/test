"""Integrity checks for exported SQLite backup files and their SHA-256 manifests."""
import hashlib
import re
from pathlib import Path


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def verify_backup_manifest(backup_path, manifest_path=None):
    """Verify exact manifest syntax, filename binding and file digest."""
    backup = Path(backup_path)
    manifest = Path(manifest_path) if manifest_path is not None else Path(str(backup) + ".sha256")
    if backup.is_symlink() or not backup.is_file():
        return {"valid": False, "reason": "backup_missing_or_unsafe", "sha256": None}
    if manifest.is_symlink() or not manifest.is_file():
        return {"valid": False, "reason": "manifest_missing_or_unsafe", "sha256": None}
    try:
        content = manifest.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return {"valid": False, "reason": "manifest_unreadable", "sha256": None}
    # Accept exactly one optional terminal LF. Do not strip arbitrary spaces,
    # CRLFs or extra lines: the manifest binds one digest to one exact filename.
    if content.endswith("\n"):
        content = content[:-1]
    if "\n" in content or "\r" in content:
        return {"valid": False, "reason": "manifest_format_invalid", "sha256": None}
    parts = content.split("  ")
    if len(parts) != 2 or not _SHA256.fullmatch(parts[0]) or parts[1] != backup.name:
        return {"valid": False, "reason": "manifest_format_invalid", "sha256": None}
    try:
        with backup.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return {"valid": False, "reason": "backup_unreadable", "sha256": None}
    if actual != parts[0]:
        return {"valid": False, "reason": "checksum_mismatch", "sha256": actual}
    return {"valid": True, "reason": None, "sha256": actual}
