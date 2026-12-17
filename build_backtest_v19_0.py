
from pathlib import Path
import ast
import zipfile
import hashlib
import shutil

ROOT = Path(__file__).resolve().parent
PROVIDER = ROOT / "ashare" / "data" / "baostock_provider.py"
CALENDAR = ROOT / "ashare" / "data" / "trade_calendar_service.py"

OUTPUT = ROOT / "stock1_backtest_v19_0_patch.zip"
WORK = ROOT / "_build_v19_0"


def read_source(path):
    if not path.exists():
        raise FileNotFoundError(f"找不到源码文件：{path}")
    return path.read_text(encoding="utf-8-sig")


def validate_ast(source, name):
    try:
        ast.parse(source, filename=name)
    except SyntaxError as exc:
        raise RuntimeError(
            f"{name} AST 语法检查失败：{exc}"
        ) from exc


def patch_provider(source):
    method_name = "    def query_trade_dates("
    if method_name in source:
        raise RuntimeError(
            "BaostockProvider 已存在 query_trade_dates，"
            "拒绝重复插入。请先检查当前源码。"
        )

    anchor = "    def get_daily_history(\n"
    if source.count(anchor) != 1:
        raise RuntimeError(
            "无法唯一定位 get_daily_history，拒绝修改。"
        )

    method = '''    def query_trade_dates(
        self,
        start_date: str,
        end_date: str,
    ) -> pd.DataFrame:
        """
        查询指定日期范围内的交易日历。

        返回 Baostock 原始字段：
            calendar_date
            is_trading_day

        调用前必须先登录。
        """
        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")

        try:
            start = datetime.strptime(
                start_date, "%Y-%m-%d"
            ).date()
            end = datetime.strptime(
                end_date, "%Y-%m-%d"
            ).date()
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "日期格式必须为 YYYY-MM-DD"
            ) from exc

        if start > end:
            raise ValueError("开始日期不能晚于结束日期")

        result = bs.query_trade_dates(
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )

        return self._query_dataframe(
            result,
            "交易日历",
        )

'''
    return source.replace(anchor, method + anchor, 1)


def patch_calendar(source):
    old = "TradeCalendar.is_open.is_(True)"
    count = source.count(old)

    if count != 2:
        raise RuntimeError(
            "交易日历服务中 is_open.is_(True) "
            f"预期出现 2 次，实际出现 {count} 次，拒绝修改。"
        )

    return source.replace(old, "TradeCalendar.is_open == 1")


def write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        content.lstrip("\ufeff"),
        encoding="utf-8",
        newline="\n",
    )


def sha256(content):
    return hashlib.sha256(
        content.encode("utf-8")
    ).hexdigest()


def main():
    if WORK.exists():
        shutil.rmtree(WORK)

    provider_source = read_source(PROVIDER)
    calendar_source = read_source(CALENDAR)

    patched_provider = patch_provider(provider_source)
    patched_calendar = patch_calendar(calendar_source)

    validate_ast(
        patched_provider,
        "ashare/data/baostock_provider.py",
    )
    validate_ast(
        patched_calendar,
        "ashare/data/trade_calendar_service.py",
    )

    patch_root = WORK / "patch"

    write_file(
        patch_root / "ashare" / "data" / "baostock_provider.py",
        patched_provider,
    )
    write_file(
        patch_root / "ashare" / "data" / "trade_calendar_service.py",
        patched_calendar,
    )

    installer = r'''from pathlib import Path
import argparse
import ast
import shutil
import sys
from datetime import datetime

parser = argparse.ArgumentParser()
parser.add_argument(
    "--project-root",
    default=None,
    help="项目根目录，默认使用补丁目录的上一级目录",
)
args = parser.parse_args()

PATCH_DIR = Path(__file__).resolve().parent / "patch"
ROOT = (
    Path(args.project_root).resolve()
    if args.project_root
    else Path(__file__).resolve().parent.parent
)

FILES = [
    Path("ashare/data/baostock_provider.py"),
    Path("ashare/data/trade_calendar_service.py"),
]

for relative in FILES:
    patch_file = PATCH_DIR / relative
    if not patch_file.is_file():
        raise FileNotFoundError(f"补丁文件缺失：{patch_file}")

    source = patch_file.read_text(encoding="utf-8")
    ast.parse(source, filename=str(relative))

backup = ROOT / (
    "_backup_v19_0_" +
    datetime.now().strftime("%Y%m%d_%H%M%S")
)
backup.mkdir(parents=True, exist_ok=False)

for relative in FILES:
    target = ROOT / relative
    if not target.is_file():
        raise FileNotFoundError(f"项目源码缺失：{target}")

    saved = backup / relative
    saved.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, saved)

try:
    for relative in FILES:
        target = ROOT / relative
        patch_file = PATCH_DIR / relative
        shutil.copy2(patch_file, target)

    for relative in FILES:
        source = (ROOT / relative).read_text(encoding="utf-8")
        ast.parse(source, filename=str(relative))

except Exception:
    for relative in FILES:
        saved = backup / relative
        if saved.exists():
            shutil.copy2(saved, ROOT / relative)
    raise

print("V19.0 补丁安装完成。")
print("已更新：")
for relative in FILES:
    print(f"  {relative}")
print(f"原文件备份：{backup}")
print("AST 语法检查通过。")
print("未运行测试、行情采集、Baostock 登录或数据库操作。")
'''

    write_file(WORK / "apply_backtest_v19_0.py", installer)

    readme = """# Stock1 V19.0 Patch

## 修改内容

1. BaostockProvider 增加 query_trade_dates。
   - 要求已登录。
   - 校验日期格式和日期范围。
   - 使用 Baostock query_trade_dates 接口。
   - 复用现有分页读取和结果检查机制。

2. trade_calendar_service.py
   - 将两处 is_open.is_(True) 改为 is_open == 1。
   - 与 TradeCalendar.is_open 的 Integer 字段类型一致。

## 数据库

- 不修改 database.py。
- 不执行数据库迁移。
- 不连接数据库。
- 保留现有 (market, trade_date) 唯一约束设计。

## 安装

在项目根目录解压：

    Expand-Archive -Path .\\stock1_backtest_v19_0_patch.zip `
        -DestinationPath .\\_patch_v19_0 -Force

然后执行：

    python .\\_patch_v19_0\\apply_backtest_v19_0.py

## 本版本未执行

- Baostock 登录或真实网络请求
- 数据采集
- 数据库读写
- 回测
- 功能测试

安装器只执行 AST 语法检查，并在安装前备份原文件。
"""

    write_file(WORK / "README_V19_0.txt", readme)

    if OUTPUT.exists():
        OUTPUT.unlink()

    with zipfile.ZipFile(
        OUTPUT, "w", compression=zipfile.ZIP_DEFLATED
    ) as archive:
        for file in WORK.rglob("*"):
            if file.is_file():
                archive.write(
                    file,
                    file.relative_to(WORK).as_posix(),
                )

    print("V19.0 补丁 ZIP 已生成：")
    print(OUTPUT)
    print(f"文件大小：{OUTPUT.stat().st_size:,} bytes")
    print()
    print("源码 SHA256：")
    print("baostock_provider.py:", sha256(patched_provider))
    print("trade_calendar_service.py:", sha256(patched_calendar))
    print()
    print("生成阶段 AST 检查通过。")
    print("没有导入项目模块，没有连接数据库，没有发送网络请求。")


if __name__ == "__main__":
    main()