# V1.3.0 production acceptance gate

This checklist applies to Docker-only deployments. Docker Compose is the application runtime. Nginx Proxy Manager (NPM) exclusively manages public domains, HTTPS, certificates, renewal and reverse-proxy rules. The project does not deploy or maintain its own Nginx/TLS layer.

## Release decision

- GO only when mandatory software gates pass for the exact candidate SHA and the operator confirms the target MySQL/NPM configuration.
- NO-GO when a mandatory check fails or a required capability is unavailable.
- Do not mark checks passed based on source inspection alone.
- Do not stop, restart, recreate, replace or switch existing production services during development or acceptance. A live upgrade is a separate operator-controlled deployment action.

## Mandatory software gates

| Area | Required evidence |
|---|---|
| Account security | Registration, username/email login, logout, session expiry/revocation, password change/reset, lockout, secure HttpOnly cookies and user data isolation |
| Research | Indicator calculations, screener filters, watchlists, historical model training, chronological calibration/test metrics, probability ranking and risk metadata |
| Paper trading | Multiple isolated accounts, cash movements, limit orders, cancellation, daily account-scoped matching, T+1, price limits, fees, fills and portfolio valuation |
| MySQL | MySQL 8.0.16+ initialization DDL executes; ORM table/column parity and account lifecycle tests pass; readiness verifies schema and foreign-key enforcement |
| Docker | Production image builds; Compose configuration validates; runtime is non-root with read-only root and dropped capabilities as configured |
| CI | Python compilation, dependency checks and the complete pytest suite execute inside Docker; MySQL 8 integration and isolated API smoke checks pass |
| API safety | Protected APIs reject missing/invalid credentials; request-size limits, security headers, readiness/liveness and no-live-broker boundaries are tested |
| Evidence | Exact candidate SHA, workflow run URL, image labels, test summaries and unresolved limitations are recorded |

## Retained V1.1.0 functional gates

- Scheduler single-instance lock, graceful shutdown, missed-run handling and stale refresh recovery remain release-blocking.
- Incremental market refresh remains idempotent, uses bounded retries and leases, and exposes partial-failure state.
- Factor/strategy APIs preserve point-in-time/no-lookahead rules, failed-quality bar exclusion, coverage visibility and deterministic ranking.
- Historical valuation/ST snapshot coverage, monitoring, webhook alert routing, deduplication and secret/path-safe logs remain integrated and tested.

## V1.2.1 functional acceptance

- Ordinary users can register, log in, recover/change passwords and use browser sessions without supplying an API key.
- Watchlists and paper accounts are isolated by authenticated user ownership.
- Technical analysis includes MA/EMA, MACD, RSI, KDJ, Bollinger Bands, ATR, CCI and volume indicators. Screener and ranking responses must preserve missing data as unknown rather than fabricate values.
- ML training uses historical daily bars, explicit forward-return targets and chronological train/calibration/validation/test windows. Calibration labels crossing the evaluation boundary are purged. Test metrics are measured on a later held-out period.
- Probabilities and risk labels are model estimates, not guarantees of future returns.
- Paper trading is simulation-only. Daily matching uses unadjusted bars and sourced historical price limits; T+1, price-limit, participation, fees and monotonic execution-date constraints must remain enforced.
- No live broker credentials, live order route or real-money trading is included.
- Historical statement growth/quality analysis is limited to fields available from the configured data sources; missing fundamental fields must remain null.
- Optional Tushare financial snapshots preserve report period and announcement date; research and screener joins must use only reports announced strictly before the signal date, and select the latest available report period. Missing statement fields remain null.


- V1.2.1 model lifecycle: fixed-parameter walk-forward OOS evidence, immutable candidate artifact identity, owner/pool isolation, dedicated unused paper-account binding, shadow execution attribution, ledger-reconstructed NAV, minimum observation/trade gates, automatic champion promotion and fail-closed rollback must be covered. Scheduler auto-execution remains opt-in and is not enabled by CI.

## Database cutover

- Use the existing MySQL database on MySQL 8.0.16 or newer.
- For a fresh empty application database, execute `sql/v1.2.0_init_mysql.sql` once, then apply all V1.2.1 lifecycle migrations in this exact order: `sql/v1.2.1_model_lifecycle_mysql.sql`、`sql/v1.2.1_rollout_nav_mysql.sql`、`sql/v1.2.1_rollout_account_source_mysql.sql`、`sql/v1.2.1_candidate_scoped_rollout_accounts_mysql.sql`、`sql/v1.2.1_promotion_observation_mysql.sql`、`sql/v1.2.1_paired_incumbent_comparison_mysql.sql`、`sql/v1.2.1_paired_order_batch_mysql.sql`、`sql/v1.2.1_paired_market_input_fingerprint_mysql.sql`. For an existing V1.2.0 database, apply only migrations not already recorded in `schema_migrations`, preserving this order. Do not treat the first four migrations as the complete V1.2.1 schema; promotion observation, paired incumbent comparison, paired order batches and market-input fingerprints are also required.
- The SQL script creates the application schema only; it does not create a database, database user or MySQL container.
- Keep `STOCK1_DATABASE_AUTO_INIT=false` and configure the same `STOCK1_DATABASE_URL` for app and scheduler.
- Old SQLite business data is intentionally not migrated. After upgrade, refresh the security master and industry classification, then run the historical market-data refresh into MySQL before using research and ML features.
- Password recovery uses the administrator reset workflow and does not require SMTP. Paper daily matching uses Baostock price-limit snapshots by default; Tushare is an optional provider.

## Docker-only validation

All Python compilation, dependency and pytest work runs inside Docker containers. The CI runner may orchestrate Docker and inspect image/Compose metadata, but must not install project Python dependencies or run project tests natively.

Example Compose validation and image build:

    docker compose -f compose.yaml -f compose.npm.yaml config --quiet
    docker build --pull -t stock1:acceptance .

## Target-host checks

- Confirm the upgraded service is healthy and uses the intended existing MySQL database.
- Confirm NPM and the API container share the intended external Docker network and HTTPS works through NPM.
- Confirm browser login works through HTTPS and session cookies persist; confirm logout revokes the session.
- Confirm optional legacy API-key access only if configured; browser login must not depend on it.
- Confirm the API cannot be reached directly from the public internet by bypassing NPM.
- Confirm DNS, certificate selection/renewal, Force SSL and proxy rules are managed in NPM.
- Confirm `.env` is protected and SMTP/Tushare secrets are not exposed in logs or API responses.

## Evidence record

Record the validated main candidate SHA and CI run URL, Docker image labels/digest, MySQL integration result, full test summary, NPM HTTPS/browser-login check, historical data bootstrap status, optional Tushare readiness and any unresolved limitations.


## V1.3.0 MySQL migrations

Use `scripts/apply_v130_mysql_migrations.sh` as the sole authoritative migration runner and ordering source. It requires all 10 V1.2.0/V1.2.1 prerequisite migration records and applies the 34 V1.3.0 migration records numbered 0023–0056. The runner owns the exact SQL-file mapping and order, skips fully registered migrations, rejects partial registration and verifies the complete version set; do not copy a second migration filename list into this document.

The release candidate CI has validated first application, idempotent re-execution and DDL-heavy migration replay on an isolated MySQL 8 environment. This does not indicate that any production database has been migrated. Production migration remains a separate operator-controlled action requiring explicit approval and a scheduled change window.


## V1.3.0 release evidence and current deployment status

- GitHub Release: [Stock1 V1.3.0](https://github.com/QFQC/test/releases/tag/v1.3.0), published and not a draft or prerelease.
- Release tag and source commit: v1.3.0 -> a2405de35a0a6c3be7aad1458b81460a4b8dedf6.
- Full CI: [run 51330494403](https://github.com/QFQC/test/actions/runs/51330494403), completed successfully for the exact release SHA; 2,617 passed, 7 skipped, 0 failed, 230 warnings. Both compile-and-test and deployment-build succeeded.
- GHCR publication: [run 51332696520](https://github.com/QFQC/test/actions/runs/51332696520), completed successfully for the exact release SHA.
- Image: ghcr.io/qfqc/test:1.3.0; immutable deployment reference: ghcr.io/qfqc/test@sha256:a2e76b9f646c94f062b60080a16dca119b03b9cf6fec495e3364f9efa81f3eb9.
- BuildKit SBOM and provenance are included in the published OCI index. GitHub persisted attestation is unavailable for this private repository and is not claimed.
- Release assets: none. The release manifest is retained separately as Actions artifact stock1-v1.3.0-release-manifest (artifact ID 17662293800, 90-day retention).

## Remaining pre-cutover and production acceptance evidence

- Browser E2E remains unverified. The repository does not currently contain a dedicated Playwright/Selenium/WebDriver/Cypress suite. Static UI-contract tests and API TestClient tests are not browser-interaction evidence. Do not mark browser login, session persistence/revocation or critical user journeys passed without real browser evidence.
- Confirm the target host, existing MySQL 8.0.16+ instance/database and least-privilege migration/runtime accounts, NPM-managed domain/HTTPS/proxy routing and intended external Docker network before a deployment window. Do not put credentials or secrets in this document.
- Before migration, the operator must confirm the target database and backup/restore arrangements provided by the existing MySQL service, then explicitly authorize the V1.3.0 migration runner. Do not run it against production as part of this preparation.
- Deploy only the immutable image digest recorded above; retain the deployment SHA, image digest, configuration version (without secret values), migration report, health/readiness result and rollback decision.
- After deployment, separately verify HTTPS browser login/logout/session behavior, user/account isolation, readiness against MySQL, expected source availability/coverage and safe scheduler/data-task behavior. Do not fabricate production data or enable live tasks without separate approval.

**Current decision: RELEASE PUBLISHED; PRODUCTION DEPLOYMENT NOT EXECUTED.** The isolated CI migration and runtime checks are not production acceptance. No production database, container, Compose project, volume, NPM configuration, scheduler or live data task has been changed by this release preparation.
