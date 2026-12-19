"""Integrity checks for exported SQLite backup files and their SHA-256 manifests."""
import hashlib
import os
import re
import stat
from pathlib import Path


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _UnsafeArtifactError(OSError):
    """An artifact is not a private, regular, single-link file."""


def _open_private_regular_file(path):
    """Open a pinned regular file and reject symlinks, special files and aliases."""
    path = Path(path)
    # O_NOFOLLOW is unavailable on some platforms (notably Windows); retain an
    # explicit symlink guard there while descriptor checks pin the opened file.
    if path.is_symlink():
        raise _UnsafeArtifactError("artifact must not be a symbolic link")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(path), flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _UnsafeArtifactError("artifact must be a regular file with exactly one hard link")
        # On platforms without O_NOFOLLOW, make sure the directory entry
        # still names the descriptor we opened. This rejects a symlink swap
        # between the pre-open check and os.open().
        path_info = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(path_info.st_mode)
            or path_info.st_dev != info.st_dev
            or path_info.st_ino != info.st_ino
        ):
            raise _UnsafeArtifactError("artifact path changed during open")
        return os.fdopen(descriptor, "rb")
    except Exception:
        os.close(descriptor)
        raise


def verify_backup_manifest(backup_path, manifest_path=None):
    """Verify exact manifest syntax, filename binding and file digest."""
    backup = Path(backup_path)
    manifest = Path(manifest_path) if manifest_path is not None else Path(str(backup) + ".sha256")
    # Reject an unsafe backup path before inspecting its sidecar. Otherwise
    # a symlinked backup with a missing manifest is misreported as merely a
    # missing manifest, hiding the unsafe artifact condition.
    try:
        with _open_private_regular_file(backup):
            pass
    except (OSError, ValueError):
        return {"valid": False, "reason": "backup_missing_or_unsafe", "sha256": None}

    try:
        with _open_private_regular_file(manifest) as stream:
            try:
                content = stream.read().decode("ascii")
            except UnicodeError:
                return {"valid": False, "reason": "manifest_unreadable", "sha256": None}
    except (OSError, ValueError):
        return {"valid": False, "reason": "manifest_missing_or_unsafe", "sha256": None}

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
        with _open_private_regular_file(backup) as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
    except _UnsafeArtifactError:
        return {"valid": False, "reason": "backup_missing_or_unsafe", "sha256": None}
    except OSError:
        return {"valid": False, "reason": "backup_unreadable", "sha256": None}
    if actual != parts[0]:
        return {"valid": False, "reason": "checksum_mismatch", "sha256": actual}
    return {"valid": True, "reason": None, "sha256": actual}
