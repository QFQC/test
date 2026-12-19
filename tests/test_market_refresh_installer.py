from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from build_market_refresh_v19_1 import FILES, INSTALLER


def _prepare(tmp_path):
    distribution = tmp_path / "distribution"
    patch_root = distribution / "patch"
    patch_root.mkdir(parents=True)
    for relative in FILES:
        patch_file = patch_root / relative
        patch_file.parent.mkdir(parents=True, exist_ok=True)
        patch_file.write_text("PATCH_VALUE = True\n", encoding="utf-8")

    installer = distribution / "apply_market_refresh_v19_1.py"
    installer.write_text(INSTALLER, encoding="utf-8")
    project = tmp_path / "project"
    (project / "ashare" / "data").mkdir(parents=True)
    collection = project / "ashare" / "data" / "collection_service.py"
    collection.write_text("ORIGINAL_VALUE = True\n", encoding="utf-8")
    return installer, project, collection


def _run(installer, project):
    return subprocess.run(
        [sys.executable, str(installer), "--project-root", str(project)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_installer_atomically_replaces_existing_and_creates_new_files(tmp_path):
    installer, project, collection = _prepare(tmp_path)

    result = _run(installer, project)

    assert result.returncode == 0, result.stderr
    assert collection.read_text(encoding="utf-8") == "PATCH_VALUE = True\n"
    for relative in FILES:
        assert (project / relative).read_text(encoding="utf-8") == "PATCH_VALUE = True\n"
    backups = list(project.glob("_backup_market_refresh_v19_1_*"))
    assert len(backups) == 1
    assert (
        backups[0] / "ashare/data/collection_service.py"
    ).read_text(encoding="utf-8") == "ORIGINAL_VALUE = True\n"


def test_installer_rejects_symlinked_target_without_touching_external_file(tmp_path):
    installer, project, collection = _prepare(tmp_path)
    external = tmp_path / "external.py"
    external.write_text("EXTERNAL_VALUE = True\n", encoding="utf-8")
    collection.unlink()
    try:
        collection.symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    result = _run(installer, project)

    assert result.returncode != 0
    assert "符号链接" in result.stderr
    assert external.read_text(encoding="utf-8") == "EXTERNAL_VALUE = True\n"
    assert not list(project.glob("_backup_market_refresh_v19_1_*"))


def test_installer_rejects_symlinked_parent_without_touching_external_tree(tmp_path):
    installer, project, _ = _prepare(tmp_path)
    external_ashare = tmp_path / "external" / "ashare"
    external_data = external_ashare / "data"
    external_data.mkdir(parents=True)
    external_collection = external_data / "collection_service.py"
    external_collection.write_text("EXTERNAL_VALUE = True\n", encoding="utf-8")
    (project / "ashare").rename(project / "ashare-original")
    try:
        (project / "ashare").symlink_to(external_ashare, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symbolic links are unavailable")

    result = _run(installer, project)

    assert result.returncode != 0
    assert "符号链接" in result.stderr
    assert external_collection.read_text(encoding="utf-8") == "EXTERNAL_VALUE = True\n"
    assert not list(project.glob("_backup_market_refresh_v19_1_*"))


def test_installer_rejects_hardlinked_target_without_modifying_alias(tmp_path):
    if not hasattr(os, "link"):
        pytest.skip("hard links are unavailable")
    installer, project, collection = _prepare(tmp_path)
    external = tmp_path / "external-hardlink.py"
    os.link(collection, external)

    result = _run(installer, project)

    assert result.returncode != 0
    assert "硬链接别名" in result.stderr
    assert external.read_text(encoding="utf-8") == "ORIGINAL_VALUE = True\n"
