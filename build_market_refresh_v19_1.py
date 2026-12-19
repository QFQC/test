from __future__ import annotations

import ast
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "_build_market_refresh_v19_1"
OUTPUT = ROOT / "stock1_market_refresh_v19_1_patch.zip"

FILES = [
    Path("ashare/data/collection_service.py"),
    Path("ashare/data/market_refresh_events.py"),
    Path("ashare/data/market_refresh_service.py"),
    Path("ashare/data/market_refresh_cli.py"),
]


def read_source(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"源码文件不存在：{path}")
    return path.read_text(encoding="utf-8-sig")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.lstrip("\ufeff"), encoding="utf-8", newline="\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


INSTALLER = r'''from __future__ import annotations

import argparse
import ast
import os
import shutil
import stat
import tempfile
from datetime import datetime
from pathlib import Path

parser = argparse.ArgumentParser(
    description="安装 Stock1 V19.1 市场数据刷新补丁"
)
parser.add_argument(
    "--project-root",
    default=None,
    help="项目根目录；默认使用补丁目录的上一级目录",
)
args = parser.parse_args()

PATCH_ROOT = Path(__file__).resolve().parent / "patch"
PROJECT_ROOT = (
    Path(args.project_root).resolve()
    if args.project_root
    else Path(__file__).resolve().parent.parent
)

FILES = [
    Path("ashare/data/collection_service.py"),
    Path("ashare/data/market_refresh_events.py"),
    Path("ashare/data/market_refresh_service.py"),
    Path("ashare/data/market_refresh_cli.py"),
]


def checked_target(relative):
    """Reject traversal, symlinked components, and non-directory parents."""
    if relative.is_absolute() or ".." in relative.parts:
        raise RuntimeError(f"不安全的补丁目标路径：{relative}")
    current = PROJECT_ROOT
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise RuntimeError(f"补丁目标路径包含符号链接：{current}")
        if index < len(relative.parts) - 1 and current.exists() and not current.is_dir():
            raise RuntimeError(f"补丁目标父路径不是目录：{current}")
    try:
        current.resolve(strict=False).relative_to(PROJECT_ROOT)
    except ValueError as exc:
        raise RuntimeError(f"补丁目标路径超出项目目录：{relative}") from exc
    if current.exists():
        info = current.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f"补丁目标不是普通文件：{current}")
        if info.st_nlink != 1:
            raise RuntimeError(f"补丁目标存在硬链接别名：{current}")
    return current


def atomic_copy(source, destination):
    """Publish a file by replacing its directory entry, never truncating a link."""
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".stock1-tmp",
        dir=str(destination.parent),
    )
    os.close(descriptor)
    try:
        shutil.copy2(source, temporary_name)
        os.replace(temporary_name, destination)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


# Validate every patch file and every existing target before creating backups
# or modifying the project. A symlink in any parent component is rejected.
for relative in FILES:
    patch_file = PATCH_ROOT / relative
    if patch_file.is_symlink() or not patch_file.is_file():
        raise FileNotFoundError(f"补丁文件缺失或不是普通文件：{patch_file}")
    ast.parse(
        patch_file.read_text(encoding="utf-8"),
        filename=str(relative),
    )
    checked_target(relative)

collection_target = checked_target(Path("ashare/data/collection_service.py"))
if not collection_target.is_file():
    raise FileNotFoundError(
        f"目标项目缺少现有采集服务：{collection_target}"
    )

backup_root = PROJECT_ROOT / (
    "_backup_market_refresh_v19_1_"
    + datetime.now().strftime("%Y%m%d_%H%M%S")
)
backup_root.mkdir(parents=True, exist_ok=False)

existing_files = []
new_files = []

for relative in FILES:
    target = checked_target(relative)
    if target.exists():
        saved = backup_root / relative
        saved.parent.mkdir(parents=True, exist_ok=True)
        atomic_copy(target, saved)
        existing_files.append(relative)
    else:
        new_files.append(relative)

try:
    for relative in FILES:
        target = checked_target(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Re-check after directory creation before publishing the file.
        target = checked_target(relative)
        atomic_copy(PATCH_ROOT / relative, target)

    # Installed files are parsed again before the installation is accepted.
    for relative in FILES:
        target = checked_target(relative)
        ast.parse(
            target.read_text(encoding="utf-8"),
            filename=str(relative),
        )

except Exception:
    for relative in existing_files:
        target = checked_target(relative)
        atomic_copy(backup_root / relative, target)
    for relative in new_files:
        target = checked_target(relative)
        if target.exists():
            target.unlink()
    raise

print("Stock1 V19.1 补丁安装完成。")
print("更新文件：")
for relative in FILES:
    print(f"  {relative}")
print(f"原文件备份：{backup_root}")
print("安装后 AST 语法检查通过。")
print("目标文件及父目录符号链接、目标文件硬链接均会被拒绝。")
print("文件通过同目录临时文件原子替换，不会跟随目标文件符号链接。")
print("安装器未导入项目模块、未连接数据库、未执行数据库迁移。")
print("安装器未登录 Baostock、未发送行情请求、未运行回测。")
'''


README = r'''# Stock1 V19.1 市场数据刷新补丁

## 本补丁包含

- ashare/data/collection_service.py
  - 为日线子任务创建增加事务内回调。
  - 父任务关联事件与子任务、股票明细在同一事务提交。
  - 复用原有子任务租约、心跳和断点续采机制。
  - 允许恢复 failed / partial 子任务，只重试未完成明细。

- ashare/data/market_refresh_events.py
  - 使用 CollectLog.message 保存版本化父任务事件。
  - 校验事件格式和连续序号。
  - 从事件日志重建阶段、计划和子任务关联。
  - 校验分组索引唯一性以及子任务与计划的一致性。

- ashare/data/market_refresh_service.py
  - 创建并运行市场刷新父任务。
  - 串行刷新股票基础信息、交易日历、日线、质量和完整性。
  - 从持久化计划恢复，不根据日期/代码猜测子任务。
  - 已完成阶段跳过；已有子任务按原 ID 核对和续跑。
  - 活跃子任务不会被并发抢跑；不一致时安全停止。

- ashare/data/market_refresh_cli.py
  - create、resume、detail 命令。

## 安装

在 Stock1 项目根目录解压：

    Expand-Archive -Path .\stock1_market_refresh_v19_1_patch.zip -DestinationPath .\_patch_market_refresh_v19_1 -Force

执行安装：

    python .\_patch_market_refresh_v19_1\apply_market_refresh_v19_1.py

也可以显式指定项目目录：

    python .\_patch_market_refresh_v19_1\apply_market_refresh_v19_1.py --project-root D:\workspace\code\python\stock1

安装器会先检查全部补丁文件和目标路径，再备份将被覆盖的原文件；目标文件或父目录存在符号链接、目标文件存在硬链接别名时会拒绝安装。文件通过同目录临时文件原子替换，安装中出现异常会回滚。
新增加的两个模块会直接安装，不会覆盖其他文件。

## 查看父任务

    python -m ashare.data.market_refresh_cli detail TASK_ID

## 创建刷新任务（真实运行命令）

    python -m ashare.data.market_refresh_cli create --scope all --mode incremental

## 恢复父任务（真实运行命令）

    python -m ashare.data.market_refresh_cli resume TASK_ID

注意：create 和 resume 是真实业务运行入口，会连接当前配置的数据库并请求 Baostock，且可能写入股票主数据、交易日历和日线行情。请确认当前配置指向预期数据库，并在决定执行前完成备份。开发和安装阶段不要执行上述业务命令。

## 数据库与安全边界

- 不修改 ashare/database.py。
- 不新增数据库表或字段，不执行迁移。
- 安装器不导入项目模块，不连接数据库，不读取或写入 data/ashare.db。
- 安装器不登录 Baostock、不发送网络请求、不运行回测。
- 本补丁仅包含四个运行时代码文件。
'''


def main() -> None:
    if len(FILES) != len(set(FILES)):
        raise RuntimeError("补丁文件清单存在重复路径")

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)

    manifest = {}
    for relative in FILES:
        source_path = ROOT / relative
        source = read_source(source_path)
        ast.parse(source, filename=str(relative))
        output_path = WORK / "patch" / relative
        write_text(output_path, source)
        manifest[relative.as_posix()] = {
            "sha256": sha256_file(output_path),
            "bytes": output_path.stat().st_size,
        }

    write_text(WORK / "apply_market_refresh_v19_1.py", INSTALLER)
    write_text(WORK / "README_V19_1.txt", README)
    write_text(
        WORK / "MANIFEST.json",
        json.dumps(
            {
                "version": "19.1",
                "files": manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )

    if OUTPUT.exists():
        OUTPUT.unlink()

    with zipfile.ZipFile(
        OUTPUT, "w", compression=zipfile.ZIP_DEFLATED
    ) as archive:
        for path in sorted(WORK.rglob("*")):
            if path.is_file():
                archive.write(
                    path,
                    path.relative_to(WORK).as_posix(),
                )

    with zipfile.ZipFile(OUTPUT, "r") as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise RuntimeError(f"ZIP 完整性检查失败：{bad_member}")
        required = {
            "apply_market_refresh_v19_1.py",
            "README_V19_1.txt",
            "MANIFEST.json",
        }
        if not required.issubset(set(archive.namelist())):
            raise RuntimeError("ZIP 缺少安装器、说明文件或清单")

    print(f"V19.1 补丁已生成：{OUTPUT}")
    print(f"ZIP 大小：{OUTPUT.stat().st_size:,} bytes")
    print("补丁文件 AST 检查通过。")
    print("构建阶段未导入项目模块、未连接数据库、未请求行情数据。")


if __name__ == "__main__":
    main()
