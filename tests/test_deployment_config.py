from __future__ import annotations

from pathlib import Path
import re

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_production_image_uses_documented_non_root_uid():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "groupadd --gid 10001 stock1" in dockerfile
    assert "useradd --uid 10001 --gid 10001 --no-create-home" in dockerfile
    assert "USER stock1" in dockerfile


def test_compose_keeps_api_loopback_and_hardened_runtime():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))

    api = compose["services"]["stock1"]
    scheduler = compose["services"]["scheduler"]

    assert api["ports"] == ["127.0.0.1:${STOCK1_PORT:-8000}:8000"]
    assert api["read_only"] is True
    assert "no-new-privileges:true" in api["security_opt"]
    assert "ALL" in api["cap_drop"]
    assert scheduler["depends_on"]["stock1"]["condition"] == "service_healthy"


def test_npm_overlay_uses_external_proxy_network_and_documented_header_forwarding():
    compose = yaml.safe_load((ROOT / "compose.npm.yaml").read_text(encoding="utf-8"))
    stock1 = compose["services"]["stock1"]

    assert compose["networks"]["npm-proxy"]["external"] is True
    assert compose["networks"]["npm-proxy"]["name"] == "${STOCK1_PROXY_NETWORK:-nginx-pm_npm-network}"
    deployment_guide = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
    assert "X-API-Key" in deployment_guide
    assert "NPM" in deployment_guide
    assert "stock1" in deployment_guide


def test_full_docker_regression_runs_on_main_and_supports_manual_dispatch():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "push:" in workflow
    assert "branches: [main]" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "main" in workflow
    assert "docker run --rm" in workflow
    assert "windows-regression:" not in workflow
    assert "python -m pip install" in workflow
    assert "runs-on: windows-latest" not in workflow



def test_production_docker_image_disables_implicit_database_initialization():
    from pathlib import Path

    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "STOCK1_DATABASE_AUTO_INIT=false" in dockerfile



def test_ci_runs_main_pushes_and_manual_dispatch_with_docker_without_host_python_matrix():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "github.event_name == 'workflow_dispatch'" in workflow
    assert "github.event_name == 'push'" in workflow
    assert "github.ref == 'refs/heads/development'" not in workflow
    assert "github.ref == 'refs/heads/dev-1.1.0'" not in workflow
    assert "startsWith(github.ref, 'refs/heads/integration/')" not in workflow
    assert "timeout-minutes: 60" in workflow
    assert "docker run --rm" in workflow
    assert "python -m compileall -q ashare" in workflow
    assert "pytest -q tests" in workflow
    assert "--deselect=" not in workflow
    assert "windows-regression:" not in workflow



def test_scheduler_calendar_start_date_is_documented_in_env_example():
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))

    assert "STOCK1_CALENDAR_START_DATE=2020-01-01" in env_example
    assert compose["services"]["scheduler"]["environment"][
        "STOCK1_CALENDAR_START_DATE"
    ] == "${STOCK1_CALENDAR_START_DATE:-2020-01-01}"


def test_scheduler_compose_passes_optional_tushare_configuration_only_to_scheduler():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    scheduler = compose["services"]["scheduler"]["environment"]
    api = compose["services"]["stock1"]["environment"]

    assert scheduler["STOCK1_PRICE_LIMIT_REFRESH_ENABLED"] == (
        "${STOCK1_PRICE_LIMIT_REFRESH_ENABLED:-false}"
    )
    assert scheduler["STOCK1_PRICE_LIMIT_HOUR"] == "${STOCK1_PRICE_LIMIT_HOUR:-17}"
    assert scheduler["STOCK1_PRICE_LIMIT_MINUTE"] == "${STOCK1_PRICE_LIMIT_MINUTE:-15}"
    assert scheduler["STOCK1_PRICE_LIMIT_BAR_SOURCE"] == (
        "${STOCK1_PRICE_LIMIT_BAR_SOURCE:-baostock}"
    )
    assert scheduler["TUSHARE_TOKEN"] == "${TUSHARE_TOKEN:-}"
    assert "TUSHARE_TOKEN" not in api

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "TUSHARE_TOKEN=" in env_example


def test_production_image_installs_optional_market_data_adapter():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements-market-data.txt" in dockerfile


def test_scheduler_compose_passes_backup_capacity_and_recovery_batch_limits():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    scheduler = compose["services"]["scheduler"]["environment"]

    assert "STOCK1_BACKUP_MIN_FREE_BYTES" not in scheduler
    assert not any("BACKUP" in key for key in scheduler)
    assert scheduler["STOCK1_RECOVERY_BATCH_SIZE"] == (
        "${STOCK1_RECOVERY_BATCH_SIZE:-20}"
    )


def test_scheduler_compose_passes_alert_dedupe_cooldown():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    scheduler = compose["services"]["scheduler"]
    assert scheduler["environment"]["STOCK1_ALERT_DEDUPE_SECONDS"] == (
        "${STOCK1_ALERT_DEDUPE_SECONDS:-300}"
    )


def test_ci_scope_uses_only_project_runtime_and_npm_checks():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    assert "database_admin.py rehearse" not in workflow
    assert "sha256sum" not in workflow.lower()
    assert "nginx:alpine" not in workflow
    assert "Validate Nginx TLS" not in workflow


def test_v1_1_functional_backtest_and_ledger_suites_are_release_blocking():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    acceptance = (
        ROOT / "deploy" / "PRODUCTION_ACCEPTANCE.md"
    ).read_text(encoding="utf-8")

    deferred_functional_suites = (
        "tests/test_backtest_bonus_entitlements.py",
        "tests/test_backtest_broker_contracts.py",
        "tests/test_backtest_dividend_receivables.py",
        "tests/test_backtest_engine_account_atomicity.py",
        "tests/test_backtest_market_events_validation.py",
        "tests/test_multi_strategy_ledger_validation.py",
    )
    assert "pytest -q tests" in workflow
    assert all(
        f"--ignore={path}" not in workflow
        for path in deferred_functional_suites
    )
    assert "deferred-v2-regression:" not in workflow
    assert "continue-on-error: true" not in workflow
    assert "Scheduler single-instance lock" in acceptance
    assert "graceful shutdown" in acceptance


def test_v1_2_app_and_docker_image_report_candidate_version_and_revision():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    web = (ROOT / "ashare" / "web.py").read_text(encoding="utf-8")
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    workflow = (ROOT / ".github" / "workflows" / "project-ci.yml").read_text(encoding="utf-8")

    assert "ARG VERSION=1.3.0" in dockerfile
    assert 'version="1.3.0"' in web
    for service_name in ("stock1", "scheduler"):
        build_args = compose["services"][service_name]["build"]["args"]
        assert build_args["VCS_REF"] == "${STOCK1_VCS_REF:-unknown}"
        assert build_args["VERSION"] == "${STOCK1_VERSION:-1.3.0}"
        assert build_args["CREATED"] == "${STOCK1_CREATED:-unknown}"
    assert '--build-arg VCS_REF="$GITHUB_SHA"' in workflow
    assert '--build-arg VERSION=1.3.0' in workflow
    assert 'test "$image_revision" = "$GITHUB_SHA"' in workflow
    assert 'test "$image_version" = "1.3.0"' in workflow



def test_ci_smoke_covers_authenticated_research_and_simulation_api_surfaces():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")

    assert "/api/v1/strategies" in workflow
    assert "/api/v1/factors" in workflow
    assert "/api/v1/paper/accounts" in workflow
    assert "/api/v1/backtests/runs" in workflow
    assert 'test "$backtest_validation_status" = "422"' in workflow
    assert 'test "$unauthorized_status" = "401"' in workflow



def test_ci_smoke_covers_data_quality_and_market_coverage_apis():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")

    assert "/api/v1/data-quality/summary?issue_limit=100" in workflow
    assert "/api/v1/market-data/coverage?sample_limit=20" in workflow
    assert "Exercise bounded data-quality and market-coverage read APIs." in workflow


def test_v130_mysql_cutover_docs_use_authoritative_runner_and_ordered_records():
    documents = (
        ROOT / "README.md",
        ROOT / "deploy" / "README.md",
        ROOT / "deploy" / "PRODUCTION_ACCEPTANCE.md",
    )

    for document in documents:
        content = document.read_text(encoding="utf-8")
        assert "`scripts/apply_v130_mysql_migrations.sh`" in content, document
        assert "0023–0056" in content, document
        assert not re.search(r"sql/v1\.3\.0_[a-z0-9_]+\.sql", content), document

    runner = (ROOT / "scripts" / "apply_v130_mysql_migrations.sh").read_text(
        encoding="utf-8"
    )
    migration_versions = []
    for line in runner.splitlines():
        if not line.lstrip().startswith("apply_migration "):
            continue
        arguments = re.match(r"""apply_migration\s+"([^"]+)"\s+\d+\s+""", line)
        assert arguments is not None, line
        migration_versions.extend(
            re.findall(r"(?<!\d)(\d{4})_v1_3_0_", arguments.group(1))
        )
    assert migration_versions == [f"{version:04d}" for version in range(23, 57)]
