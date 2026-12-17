
from pathlib import Path
import ast
import sys

ROOT = Path(__file__).resolve().parent

TARGETS = [
    ROOT / "ashare" / "data" / "baostock_provider.py",
    ROOT / "ashare" / "data" / "trade_calendar_service.py",
]

KEYWORDS = (
    "calendar", "trade_date", "trade_day", "is_open",
    "交易日", "交易日历", "sqlite", "session",
    "insert", "update", "upsert", "commit",
)

def inspect_file(path):
    if not path.exists():
        return f"\n{'=' * 70}\n文件不存在：{path}\n"

    source = path.read_text(encoding="utf-8-sig")
    lines = source.splitlines()
    output = [
        f"\n{'=' * 70}",
        f"文件：{path.relative_to(ROOT)}",
        f"总行数：{len(lines)}",
        f"{'=' * 70}",
        "\n【完整源码】",
    ]

    output.extend(
        f"{i:04d}: {line}"
        for i, line in enumerate(lines, 1)
    )

    try:
        tree = ast.parse(source)
        output.append("\n【AST 结构】")

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                output.append(
                    f"函数：{node.name}，"
                    f"行号：{node.lineno}，"
                    f"参数：{ast.unparse(node.args)}"
                )
            elif isinstance(node, ast.ClassDef):
                output.append(
                    f"类：{node.name}，行号：{node.lineno}"
                )

    except SyntaxError as exc:
        output.append(f"\nAST 解析错误：{exc}")

    return "\n".join(output)


def main():
    reports = []

    for path in TARGETS:
        reports.append(inspect_file(path))

    report = "\n".join(reports)

    output_path = ROOT / "v19_source_report.txt"
    output_path.write_text(report, encoding="utf-8")

    print("V19 源码提取完成")
    print(f"报告文件：{output_path}")
    print(f"报告大小：{len(report.encode('utf-8')):,} bytes")
    print("\n请将下面的源码报告内容复制给 ChatGPT：\n")
    print(report)


if __name__ == "__main__":
    main()
