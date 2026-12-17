from pathlib import Path
import ast

ROOT = Path(__file__).resolve().parent
REPORT = ROOT / "v19_1_source_report.txt"

TARGET_DIRS = [
    ROOT / "ashare" / "data",
    ROOT / "ashare" / "services",
    ROOT / "ashare" / "cli",
]

KEYWORDS = (
    "collect", "sync", "refresh", "update",
    "storage", "provider", "calendar", "download",
    "daily", "stock_basic", "industry",
)


def read_source(path):
    return path.read_text(
        encoding="utf-8-sig",
        errors="replace",
    )


def describe_python_file(path):
    source = read_source(path)
    lines = source.splitlines()

    result = [
        "=" * 76,
        f"文件：{path.relative_to(ROOT)}",
        f"行数：{len(lines)}",
        "=" * 76,
    ]

    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        result.append(f"AST解析失败：{exc}")
        return result

    result.append("[模块级结构]")

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [
                arg.arg for arg in node.args.args
            ]
            result.append(
                f"函数 {node.name}({', '.join(args)}) "
                f"行号={node.lineno}"
            )

        elif isinstance(node, ast.ClassDef):
            result.append(
                f"类 {node.name} 行号={node.lineno}"
            )
            for item in node.body:
                if isinstance(
                    item,
                    (ast.FunctionDef, ast.AsyncFunctionDef),
                ):
                    args = [
                        arg.arg for arg in item.args.args
                    ]
                    result.append(
                        f"  方法 {item.name}"
                        f"({', '.join(args)}) "
                        f"行号={item.lineno}"
                    )

    result.append("[模块导入]")

    for node in tree.body:
        if isinstance(node, ast.Import):
            result.append(
                "import " + ", ".join(
                    alias.name for alias in node.names
                )
            )
        elif isinstance(node, ast.ImportFrom):
            names = ", ".join(
                alias.name for alias in node.names
            )
            result.append(
                f"from {node.module} import {names}"
            )

    result.append("[关键词命中行]")

    for number, line in enumerate(lines, 1):
        if any(word in line.lower() for word in KEYWORDS):
            result.append(f"{number:04d}: {line.rstrip()}")

    return result


def main():
    report = [
        "V19.1 数据中心源码结构报告",
        f"项目目录：{ROOT}",
        "",
        "========== 目标目录文件清单 ==========",
    ]

    files = []

    for directory in TARGET_DIRS:
        report.append(f"\n目录：{directory.relative_to(ROOT)}")

        if not directory.exists():
            report.append("目录不存在")
            continue

        for path in sorted(directory.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            files.append(path)
            report.append(
                f"  {path.relative_to(ROOT)}"
            )

    report.append("\n========== 项目根目录 Python 入口 ==========")

    for path in sorted(ROOT.glob("*.py")):
        report.append(f"  {path.name}")

    report.append("\n========== 模块结构详情 ==========")

    for path in files:
        report.extend(describe_python_file(path))
        report.append("")

    content = "\n".join(report)
    REPORT.write_text(content, encoding="utf-8")

    print("V19.1 源码结构提取完成")
    print(f"扫描 Python 文件：{len(files)}")
    print(f"报告文件：{REPORT}")
    print(f"报告大小：{REPORT.stat().st_size:,} bytes")
    print()
    print(content)


if __name__ == "__main__":
    main()