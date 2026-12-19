# Production acceptance gate

This checklist applies to Docker-only deployments. Docker Compose is the only supported application runtime. Nginx Proxy Manager (NPM) exclusively manages public domains, HTTPS, certificates, renewal and reverse-proxy rules. The project does not deploy or maintain its own Nginx/TLS layer.

## Release decision

- GO only when every mandatory software gate has recorded evidence for the exact candidate SHA and the operator has completed target-host checks.
- NO-GO when a mandatory check fails, is skipped without an approved reason, or lacks evidence.
- Do not mark checks passed based on source inspection alone.
- Do not stop, restart, recreate, replace or switch existing production services during acceptance. Any potentially disruptive deployment action requires separate approval and a maintenance window.

## Mandatory software gates

| Area | Required evidence |
|---|---|
| Core data/research | Market query, data-quality visibility, failed-quality row exclusion, strategy/factor and point-in-time checks |
| API/dashboard | API-key enforcement, request limits including chunked bodies, readiness/liveness, no broker or real-order routes |
| Docker | Production image builds; Compose configuration validates; runtime is non-root with read-only root and dropped capabilities as configured |
| CI | Compile, dependency checks and regression tests execute inside Docker containers; no host-native Python or Windows test matrix |
| API smoke | Container readiness succeeds; valid X-API-Key is accepted; missing/invalid key is rejected |
| Research baseline | Deterministic baseline research/backtest smoke and shared safety checks pass |
| Evidence | Exact candidate SHA, workflow run IDs, image digest, test summaries and unresolved risks are recorded |

## V1.1.0 functional acceptance

- Scheduler single-instance lock, graceful shutdown, missed-run handling and stale refresh recovery are validated in isolated tests.
- Incremental market refresh is idempotent, uses bounded retries and leases, and exposes partial-failure state.
- Factor/strategy APIs preserve point-in-time/no-lookahead rules, failed-quality bar exclusion, coverage visibility and deterministic ranking.
- Historical valuation/ST snapshot coverage and backfill behavior are measured and documented.
- Monitoring, webhook alert routing, deduplication and secret/path-safe logs are validated.
- Deployment configuration and container API smoke checks pass.

Database backup, checksum, restore and isolated-recovery procedures are deferred to the single final project-wide release acceptance. Existing backup Manifest, backup/restore code, maintenance jobs, configuration and tests must remain present and integrated.

## Docker-only validation

All Python compilation, dependency and pytest work runs inside Docker containers. The CI runner may orchestrate Docker and inspect image/Compose metadata, but must not install project Python dependencies or run project tests natively.

Example Compose validation and image build:

    STOCK1_API_KEY=ci-only-placeholder-key-with-at-least-32-bytes docker compose -f compose.yaml -f compose.npm.yaml config --quiet
    docker build --pull -t stock1:acceptance .

## Target-host acceptance (read-only)

- Confirm the API container is healthy and existing production services remain undisturbed.
- Confirm NPM and the API container share the intended external Docker network.
- Confirm NPM forwards to service DNS name stock1, port 8000, using HTTP internally.
- Confirm the public endpoint succeeds over HTTPS through NPM.
- Confirm NPM forwards X-API-Key unchanged; a valid key succeeds and missing/invalid keys receive HTTP 401.
- Confirm the API cannot be reached directly from the public internet by bypassing NPM.
- Confirm DNS, certificate selection/renewal, Force SSL and proxy rules are managed in NPM.
- Confirm .env is protected and the API key is unique, random and at least 32 bytes.
- Confirm logs and container security settings without restarting or changing services.

## Evidence record

For each candidate, record the validated main candidate SHA and CI run URLs, Docker image digest, Compose validation and container smoke results, NPM network/HTTPS/API-key/public-ingress checks, test summaries, unresolved risks and any separately approved deployment sign-off.
