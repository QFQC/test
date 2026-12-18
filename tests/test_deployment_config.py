from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_production_image_uses_documented_non_root_uid():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "groupadd --gid 10001 stock1" in dockerfile
    assert "useradd --uid 10001 --gid 10001 --no-create-home" in dockerfile
    assert "USER stock1" in dockerfile


def test_compose_keeps_api_loopback_only_and_backup_mount_read_only():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))

    api = compose["services"]["stock1"]
    scheduler = compose["services"]["scheduler"]

    assert api["ports"] == ["127.0.0.1:${STOCK1_PORT:-8000}:8000"]
    assert api["read_only"] is True
    assert "no-new-privileges:true" in api["security_opt"]
    assert "ALL" in api["cap_drop"]
    assert any(
        isinstance(volume, str) and volume.endswith(":${STOCK1_BACKUP_EXPORT_DIR:-/external-backups}:ro")
        for volume in api["volumes"]
    )
    assert any(
        isinstance(volume, str) and volume.endswith(":${STOCK1_BACKUP_EXPORT_DIR:-/external-backups}")
        for volume in scheduler["volumes"]
    )
    assert scheduler["depends_on"]["stock1"]["condition"] == "service_healthy"
    assert api["environment"]["STOCK1_BACKUP_MAX_AGE_HOURS"] == "${STOCK1_BACKUP_MAX_AGE_HOURS:-36}"


def test_npm_overlay_uses_external_proxy_network_and_documented_header_forwarding():
    compose = yaml.safe_load((ROOT / "compose.npm.yaml").read_text(encoding="utf-8"))
    stock1 = compose["services"]["stock1"]

    assert compose["networks"]["npm-proxy"]["external"] is True
    assert compose["networks"]["npm-proxy"]["name"] == "${STOCK1_PROXY_NETWORK:-nginx-pm_npm-network}"
    deployment_guide = (ROOT / "deploy" / "README.md").read_text(encoding="utf-8")
    assert "X-API-Key" in deployment_guide
    assert "NPM" in deployment_guide
    assert "stock1" in deployment_guide


def test_full_docker_ci_runs_for_ready_prs_or_manual_validation():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "\npull_request:" in workflow
    assert "      - ready_for_review" in workflow
    assert "\npush:" not in workflow
    assert "docker run --rm" in workflow
    assert "windows-regression:" not in workflow
    assert "python -m pip install" in workflow
    assert "runs-on: windows-latest" not in workflow



def test_production_docker_image_disables_implicit_database_initialization():
    from pathlib import Path

    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "STOCK1_DATABASE_AUTO_INIT=false" in dockerfile



def test_ci_covers_release_and_integration_branches_without_host_python_matrix():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "      - development" in workflow
    assert "      - dev-1.1.0" in workflow
    assert "startsWith(github.ref, 'refs/heads/integration/')" in workflow
    assert "timeout-minutes: 60" in workflow
    assert "python -m compileall -q ashare" in workflow
    assert "pytest -q tests" in workflow
    assert "windows-regression:" not in workflow



def test_scheduler_calendar_start_date_is_documented_in_env_example():
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))

    assert "STOCK1_CALENDAR_START_DATE=2020-01-01" in env_example
    assert compose["services"]["scheduler"]["environment"][
        "STOCK1_CALENDAR_START_DATE"
    ] == "${STOCK1_CALENDAR_START_DATE:-2020-01-01}"


def test_scheduler_compose_passes_alert_dedupe_cooldown():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    scheduler = compose["services"]["scheduler"]
    assert scheduler["environment"]["STOCK1_ALERT_DEDUPE_SECONDS"] == (
        "${STOCK1_ALERT_DEDUPE_SECONDS:-300}"
    )


def test_ci_does_not_make_backup_restore_or_project_nginx_acceptance_requirements():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    assert "database_admin.py rehearse" not in workflow
    assert "sha256" not in workflow.lower()
    assert "nginx:alpine" not in workflow
    assert "Validate Nginx TLS" not in workflow


def test_v1_1_scheduler_operations_are_release_blocking():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    acceptance = (
        ROOT / "deploy" / "PRODUCTION_ACCEPTANCE.md"
    ).read_text(encoding="utf-8")
    assert "--ignore=tests/test_scheduler_operations.py" not in workflow
    assert "tests/test_scheduler_operations.py" not in workflow.split(
        "deferred-v2-regression:", 1
    )[1]
    assert "Scheduler single-instance lock" in acceptance
    assert "graceful shutdown" in acceptance
