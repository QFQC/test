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


def test_reverse_proxy_enforces_tls_security_and_request_limits():
    nginx = (ROOT / "deploy" / "nginx" / "stock1.conf").read_text(
        encoding="utf-8"
    )

    for directive in (
        "ssl_protocols TLSv1.2 TLSv1.3",
        "ssl_session_tickets off",
        "client_body_timeout 10s",
        "client_header_timeout 10s",
        "proxy_set_header X-Forwarded-For $remote_addr",
        "proxy_hide_header X-Powered-By",
        "Strict-Transport-Security",
        "X-Content-Type-Options",
        "X-Frame-Options",
        "Content-Security-Policy",
        "client_max_body_size 1m",
        "limit_req zone=stock1_api",
        "proxy_read_timeout 120s",
    ):
        assert directive in nginx


def test_full_regression_workflow_is_manual_during_feature_development():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "\npush:" not in workflow
    assert "\npull_request:" not in workflow



def test_production_docker_image_disables_implicit_database_initialization():
    from pathlib import Path

    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert "STOCK1_DATABASE_AUTO_INIT=false" in dockerfile



def test_full_acceptance_workflow_is_manual_and_development_only():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "\npush:" not in workflow
    assert "\npull_request:" not in workflow
    assert workflow.count("if: github.ref == 'refs/heads/development'") == 4
    assert "timeout-minutes: 45" in workflow
    assert "timeout-minutes: 60" in workflow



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


def test_deployment_smoke_runs_non_destructive_restore_rehearsal():
    workflow = (
        ROOT / ".github" / "workflows" / "project-ci.yml"
    ).read_text(encoding="utf-8")
    assert "python database_admin.py rehearse --backup" in workflow
    assert "--rehearsal-dir data/rehearsal-smoke" in workflow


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
    assert "Scheduler operations are part of the" in acceptance
