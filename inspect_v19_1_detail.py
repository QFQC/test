
from pathlib import Path
import ast

ROOT = Path(__file__).resolve().parent
REPORT = ROOT / "v19_1_detail_report.txt"

TARGETS = {
    "ashare/database.py": {
        "classes": [
            "CollectTask",
            "CollectTaskItem",
            "CollectLog",
            "DataSource",
            "TradeCalendar",
        ],
    },
    "ashare/data/collection_service.py": {
        "functions": [
            "_refresh_task_summary",
            "resume_collect_task",
            "collect_daily_bars",
            "get_task_detail",
        ],
    },
    "ashare/data/stock_service.py": {
        "functions": [
            "sync_stock_basic",
            "refresh_stock_basic",
        ],
    },
    "ashare/data/trade_calendar_service.py": {
        "functions": [
            "sync_trade_calendar",
            "refresh_trade_calendar",
        ],
    },
    "ashare/data/market_data_service.py": {
        "functions": [
            "plan_daily_bar_update",
            "execute_daily_bar_update",
            "update_daily_bars",
        ],
    },
}


def extract_nodes(tree, source, wanted):
    lines = source.splitlines()
    result = []

    for node in ast.walk(tree):
        name = getattr(node, "name", None)
        if name not in wanted:
            continue

        if not isinstance(
            node,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
            ),
        ):
            continue

        start = node.lineno
        end = getattr(node, "end_lineno", start)

        result.append(
            (start, end, name, "\n".join(lines[start - 1:end]))
        )

    return sorted(result, key=lambda item: item[0])


def main():
    output = [
        "V19.1 关键接口详细源码报告",
        f"项目目录：{ROOT}",
    ]

    for relative, config in TARGETS.items():
        path = ROOT / relative

        output.extend([
            "",
            "=" * 78,
            f"文件：{relative}",
            "=" * 78,
        ])

        if not path.exists():
            output.append("文件不存在")
            continue

        source = path.read_text(
            encoding="utf-8-sig",
            errors="replace",
        )

        try:
            tree = ast.parse(source, filename=relative)
        except SyntaxError as exc:
            output.append(f"AST 解析失败：{exc}")
            continue

        wanted = set(
            config.get("classes", [])
            + config.get("functions", [])
        )

        found = extract_nodes(tree, source, wanted)

        found_names = {item[2] for item in found}
        missing = wanted - found_names

        for start, end, name, body in found:
            output.extend([
                "",
                f"--- {name}（第 {start}-{end} 行）---",
                body,
            ])

        if missing:
            output.append(
                f"未找到：{', '.join(sorted(missing))}"
            )

    content = "\n".join(output)
    REPORT.write_text(content, encoding="utf-8")

    print("V19.1 关键接口提取完成")
    print(f"报告大小：{REPORT.stat().st_size:,} bytes")
    print(f"报告位置：{REPORT}")
    print()
    print(content)


if __name__ == "__main__":
    main()