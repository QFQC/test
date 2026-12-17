
from __future__ import annotations

import ast
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT / "_build_v18_7"
ZIP_PATH = ROOT / "stock1_backtest_v18_7_patch.zip"

REGISTRY = ROOT / "ashare" / "backtest" / "run_registry.py"
CLI = ROOT / "ashare" / "backtest" / "registry_cli.py"

AUDIT_METHOD = r'''
    def audit_registry(self, *, strict: bool = False) -> dict:
        """Read-only deep consistency audit. Never repairs or writes records."""
        issues = []
        runs, experiments, batches = {}, {}, {}

        def issue(severity, code, **details):
            issues.append({"severity": severity, "code": code, **details})

        def load_dir(directory, kind, id_key, target):
            for path in sorted(directory.glob("*.json")):
                try:
                    record = _read_json(path)
                except Exception as exc:
                    issue("error", "invalid_json", record_type=kind,
                          file=path.name,
                          message=f"{type(exc).__name__}: {exc}")
                    continue
                rid = record.get(id_key)
                if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
                    issue("error", "invalid_record_id",
                          record_type=kind, file=path.name)
                    continue
                if rid != path.stem:
                    issue("error", "id_filename_mismatch",
                          record_type=kind, file=path.name,
                          record_id=rid, expected_id=path.stem)
                if rid in target:
                    issue("error", "duplicate_record_id",
                          record_type=kind, record_id=rid)
                else:
                    target[rid] = record

        load_dir(self.runs_dir, "run", "run_id", runs)
        load_dir(self.experiments_dir, "experiment",
                 "experiment_id", experiments)

        valid_status = {"running", "completed", "failed", "cancelled"}

        for rid, run in runs.items():
            if run.get("schema_version") != self.SCHEMA_VERSION:
                issue("warning", "run_schema_version_mismatch",
                      run_id=rid, schema_version=run.get("schema_version"))

            if run.get("status") not in valid_status:
                issue("error", "invalid_run_status", run_id=rid,
                      status=run.get("status"))

            for field in ("attempt", "revision"):
                value = run.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    issue("error", "invalid_run_counter",
                          run_id=rid, field=field, value=value)

            tags = run.get("tags")
            if not isinstance(tags, list) or any(not isinstance(x, str) for x in tags):
                issue("error", "invalid_run_tags", run_id=rid)

            metadata = run.get("metadata")
            if not isinstance(metadata, dict):
                issue("error", "invalid_run_metadata", run_id=rid)
                metadata = {}

            if run.get("status") == "completed" and not isinstance(run.get("result"), dict):
                issue("warning", "completed_run_missing_result", run_id=rid)

            experiment_id = run.get("experiment_id")
            if experiment_id is not None:
                if not isinstance(experiment_id, str) or not _ID_RE.fullmatch(experiment_id):
                    issue("error", "invalid_run_experiment_id", run_id=rid)
                else:
                    exp = experiments.get(experiment_id)
                    if exp is None:
                        issue("error", "missing_experiment",
                              run_id=rid, experiment_id=experiment_id)
                    elif not isinstance(exp.get("run_ids"), list) or rid not in exp["run_ids"]:
                        issue("error", "missing_experiment_backlink",
                              run_id=rid, experiment_id=experiment_id)

            batch_id = metadata.get("batch_id")
            if batch_id is not None:
                if not isinstance(batch_id, str) or not _ID_RE.fullmatch(batch_id):
                    issue("error", "invalid_batch_id_in_run", run_id=rid)
                elif not (self.optimization_batches_dir / f"{batch_id}.json").is_file():
                    issue("warning", "missing_optimization_batch",
                          run_id=rid, batch_id=batch_id)

        for eid, exp in experiments.items():
            if exp.get("schema_version") != self.SCHEMA_VERSION:
                issue("warning", "experiment_schema_version_mismatch",
                      experiment_id=eid)

            run_ids = exp.get("run_ids")
            if not isinstance(run_ids, list):
                issue("error", "invalid_experiment_run_ids", experiment_id=eid)
                continue

            valid_ids = [x for x in run_ids if isinstance(x, str)]
            if len(valid_ids) != len(set(valid_ids)):
                issue("error", "duplicate_experiment_run_id", experiment_id=eid)

            for rid in run_ids:
                if not isinstance(rid, str):
                    issue("error", "invalid_experiment_run_id",
                          experiment_id=eid, run_id=repr(rid))
                    continue
                run = runs.get(rid)
                if run is None:
                    issue("error", "dangling_experiment_run",
                          experiment_id=eid, run_id=rid)
                elif run.get("experiment_id") != eid:
                    issue("error", "experiment_backlink_mismatch",
                          experiment_id=eid, run_id=rid)

        for path in sorted(self.optimization_batches_dir.glob("*.json")):
            try:
                payload = _read_json(path)
            except Exception as exc:
                issue("error", "invalid_json", record_type="optimization_batch",
                      file=path.name,
                      message=f"{type(exc).__name__}: {exc}")
                continue

            batch = payload.get("batch")
            if not isinstance(batch, dict):
                issue("error", "missing_batch_payload", file=path.name)
                continue

            bid = batch.get("batch_id")
            if not isinstance(bid, str) or not _ID_RE.fullmatch(bid):
                issue("error", "invalid_batch_record_id", file=path.name)
                continue
            if bid != path.stem:
                issue("error", "id_filename_mismatch",
                      record_type="optimization_batch", file=path.name,
                      record_id=bid, expected_id=path.stem)
            if bid in batches:
                issue("error", "duplicate_record_id",
                      record_type="optimization_batch", batch_id=bid)
                continue
            batches[bid] = payload

            state = batch.get("registration_status")
            if state not in {"registering", "completed"}:
                issue("error", "invalid_batch_registration_status",
                      batch_id=bid, registration_status=state)
            elif state == "registering":
                issue("warning", "incomplete_batch_registration", batch_id=bid)

            if batch.get("method") not in {"grid_search", "holdout", "walk_forward"}:
                issue("error", "invalid_batch_method", batch_id=bid)

            eid = batch.get("experiment_id")
            if not isinstance(eid, str) or eid not in experiments:
                issue("error", "batch_missing_experiment",
                      batch_id=bid, experiment_id=eid)

            if not isinstance(payload.get("result"), dict):
                issue("error", "missing_batch_result", batch_id=bid)

            records = batch.get("trial_records")
            if not isinstance(records, list):
                issue("error", "invalid_batch_trial_records", batch_id=bid)
                continue

            seen = set()
            for trial in records:
                if not isinstance(trial, dict):
                    issue("error", "invalid_trial_record", batch_id=bid)
                    continue

                rid = trial.get("run_id")
                if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
                    issue("error", "trial_missing_or_invalid_run_id", batch_id=bid)
                    continue
                if rid in seen:
                    issue("error", "duplicate_batch_trial_run",
                          batch_id=bid, run_id=rid)
                    continue
                seen.add(rid)

                run = runs.get(rid)
                if run is None:
                    issue("error", "missing_trial_run", batch_id=bid, run_id=rid)
                    continue

                metadata = run.get("metadata")
                if not isinstance(metadata, dict) or metadata.get("batch_id") != bid:
                    issue("error", "trial_batch_link_mismatch",
                          batch_id=bid, run_id=rid)

                if run.get("experiment_id") != eid:
                    issue("error", "trial_experiment_link_mismatch",
                          batch_id=bid, run_id=rid)

                trial_status = trial.get("status")
                run_status = run.get("status")
                if trial_status == "failed" and run_status != "failed":
                    issue("error", "trial_run_status_mismatch",
                          batch_id=bid, run_id=rid,
                          trial_status=trial_status, run_status=run_status)
                elif trial_status in {"ok", "completed"} and run_status != "completed":
                    issue("error", "trial_run_status_mismatch",
                          batch_id=bid, run_id=rid,
                          trial_status=trial_status, run_status=run_status)

        errors = sum(x["severity"] == "error" for x in issues)
        warnings = sum(x["severity"] == "warning" for x in issues)
        strict_ok = errors == 0 and warnings == 0

        return {
            "ok": errors == 0,
            "strict_ok": strict_ok,
            "store": str(self.root),
            "summary": {
                "runs": len(runs),
                "experiments": len(experiments),
                "optimization_batches": len(batches),
                "errors": errors,
                "warnings": warnings,
            },
            "issues": issues,
            "recovery_hints": [
                "先备份整个任务注册目录，再处理错误记录。",
                "不要直接删除存在关联关系的 run 或 optimization batch。",
                "registering 批次应先核实对应任务是否已完成注册。",
                "本审计只读，不会自动修复或改写任何 JSON 文件。",
            ],
        }
'''

def main():
    if not REGISTRY.is_file() or not CLI.is_file():
        raise SystemExit("找不到 ashare/backtest/run_registry.py 或 registry_cli.py")

    original_registry = REGISTRY.read_text(encoding="utf-8")
    original_cli = CLI.read_text(encoding="utf-8")

    marker = "    def audit_registry("
    if marker not in original_registry:
        raise SystemExit("未找到 audit_registry，拒绝修改未知版本源码")

    # V18.6 中 audit_registry 是类的最后一个方法。
    prefix = original_registry[:original_registry.index(marker)]
    new_registry = prefix + AUDIT_METHOD.lstrip("\n") + "\n"

    old_cli_line = '    sub.add_parser("audit", help="只读检查任务/实验/优化批次记录一致性")'
    new_cli_line = '''    audit = sub.add_parser("audit", help="只读检查任务/实验/优化批次记录一致性")
    audit.add_argument("--strict", action="store_true",
                       help="严格模式：存在 warning 或 error 时返回非零退出码")'''

    if old_cli_line not in original_cli:
        raise SystemExit("CLI audit 命令结构与预期不符，拒绝修改")

    new_cli = original_cli.replace(old_cli_line, new_cli_line)
    new_cli = new_cli.replace(
        '            result = registry.audit_registry()',
        '            result = registry.audit_registry(strict=args.strict)'
    )
    new_cli = new_cli.replace(
        '    print(json.dumps(result, ensure_ascii=False, indent=2))\n    return 0',
        '    print(json.dumps(result, ensure_ascii=False, indent=2))\n'
        '    if args.command == "audit" and args.strict and not result.get("strict_ok", False):\n'
        '        return 2\n'
        '    return 0'
    )

    (PACKAGE / "ashare" / "backtest").mkdir(parents=True, exist_ok=True)
    (PACKAGE / "tests").mkdir(parents=True, exist_ok=True)

    files = {
        PACKAGE / "ashare" / "backtest" / "run_registry.py": new_registry,
        PACKAGE / "ashare" / "backtest" / "registry_cli.py": new_cli,
    }

    for path, content in files.items():
        ast.parse(content, filename=str(path))
        path.write_text(content, encoding="utf-8")

    # 安装器：先备份，再替换；只做 AST 语法检查。
    installer = r'''
from pathlib import Path
import ast
import shutil
import sys

root = Path.cwd()
backup = root / "_backup_v18_7"
backup.mkdir(exist_ok=True)

targets = [
    Path("ashare/backtest/run_registry.py"),
    Path("ashare/backtest/registry_cli.py"),
]

source_root = Path(__file__).resolve().parent
for rel in targets:
    src = source_root / rel
    dst = root / rel
    if not src.is_file() or not dst.is_file():
        raise SystemExit(f"文件不存在，停止安装：{rel}")
    old = backup / rel.name
    if not old.exists():
        shutil.copy2(dst, old)
    content = src.read_text(encoding="utf-8")
    ast.parse(content, filename=str(rel))
    dst.write_text(content, encoding="utf-8")
    print(f"已更新：{rel}")

print("V18.7 补丁安装及 AST 语法检查完成。")
print("原文件备份目录：_backup_v18_7")
print("未运行测试、回测、行情采集或数据库操作。")
'''

    (PACKAGE / "apply_backtest_v18_7.py").write_text(installer, encoding="utf-8")

    readme = """# V18.7 深度审计补丁

## 安装
在项目根目录运行：
```powershell
python .\\_patch_v18_7\\apply_backtest_v18_7.py
```

## 使用
```powershell
python -m ashare.backtest.registry_cli --store .\\backtest_runs audit
python -m ashare.backtest.registry_cli --store .\\backtest_runs audit --strict
```

将 backtest_runs 替换为实际任务注册目录。

普通模式：发现 error 时 ok=false。
严格模式：出现 warning 或 error 时 strict_ok=false，CLI 返回 2。

审计只读，不自动修复 JSON，不操作行情数据库。
安装器只执行 AST 语法检查，不运行测试、回测或采集。
"""
    (PACKAGE / "README_V18_7.md").write_text(readme, encoding="utf-8")

    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in PACKAGE.rglob("*"):
            if path.is_file():
                zf.write(path, path.relative_to(PACKAGE))

    print(f"V18.7 ZIP 已生成：{ZIP_PATH}")
    print(f"文件大小：{ZIP_PATH.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
