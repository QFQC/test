# 项目统一开发、部署与验收原则

> **规则优先级说明（2026-12-21）**：本文件仅补充 Docker/NPM 与生产安全原则。分支、CI、MySQL、备份功能和版本验收冲突时，必须以 `docs/DEVELOPMENT_RULES.md` 为准；当前项目不增加独立数据库备份功能，依赖 MySQL 服务侧保障。


本文是 Stock1 项目跨版本的权威工程约定。适用于所有当前及后续版本、开发分支、CI、部署文档、生产变更和发布验收。若旧文档与本文冲突，以本文为准；后续修改旧文档时应逐步消除冲突。

## 1. 唯一运行与部署形态：Docker

- 项目只以 Docker 容器作为运行和部署形态，通过 Docker Compose 编排服务。
- 不支持、也不要求在宿主机 Linux 或 Windows 上直接安装 Python、启动应用或运行项目服务。
- Linux/Windows 可以作为 Docker 宿主机或开发操作系统，但宿主机只负责 Docker/Compose、文件和网络管理；应用运行环境统一在容器内。
- 自动化测试、依赖检查、编译检查和部署冒烟测试应在 Docker 容器/镜像中执行。CI Runner 可以使用 Linux 主机来调用 Docker，但不得把“原生 Linux Python 环境测试”或“原生 Windows Python 环境测试”作为项目验收要求。
- 不建立 Windows 原生回归矩阵。跨平台验收的重点是 Docker/Compose 在目标 Docker 环境中的行为，而不是宿主机 Python 兼容性。

## 2. 反向代理、域名与 HTTPS：统一由 NPM 管理

- 不将项目自带 Nginx 作为部署依赖。
- 不新增、不维护项目 Nginx 配置、TLS 证书、证书申请、续期或 Nginx 配置语法检查。
- Docker Compose 负责运行 stock1 API 容器，并通过 NPM 管理的外部 Docker 网络让 NPM 访问 API。
- 域名解析、HTTPS、证书申请与续期、反向代理规则、TLS 策略均由 Nginx Proxy Manager（NPM）负责。
- 项目文档只说明 stock1 API 的容器网络接入参数和 NPM 所需代理目标，不接管 NPM 自身的部署、证书或配置生命周期。
- API 服务不应直接暴露到公网。按部署环境限制 API 端口，仅允许 NPM 所在网络访问。
- NPM 代理必须正确转发浏览器会话 Cookie；可选 legacy `X-API-Key` 仅供管理/自动化客户端使用，不得记录或覆盖。owner-scoped 业务接口必须要求真实登录用户身份，不能把共享 API Key 当作用户身份。验收需验证登录会话、权限隔离及 HTTPS 外部访问。

## 3. 生产安全与变更保护

- 未经用户明确授权，不得停止、重启、重建、替换或切换现有生产容器、Compose 项目、网络、卷或服务。
- 不得执行可能中断历史行情采集、任务恢复或数据库访问的操作；生产环境状态检查优先采用只读方式。
- 代码部署、服务重启、数据库迁移及其他有中断风险的操作必须单独评估影响并获得明确授权。
- CI 和自动化开发不得连接生产数据库、触发生产行情采集或操作生产容器。

## 4. 数据库备份与恢复边界

- 当前正式业务数据库为 MySQL 8；项目不实现、不维护独立数据库备份、校验和、恢复或隔离恢复功能。
- 数据库持久化、高可用与备份由用户现有 MySQL 服务/托管方案负责；应用不创建额外 SQLite 生产副本或备份任务。
- 数据库迁移、配置和版本更新仍是独立的受控发布操作，未经授权不得对生产数据库执行写入。

## 5. 生产验收重点

每个版本的部署验收至少覆盖：

1. Docker 镜像可构建，Compose 配置可解析，容器能按预期启动。
2. stock1 API 容器健康检查及就绪检查通过。
3. NPM 能通过约定的 Docker 网络访问 stock1 API。
4. NPM 配置的域名、HTTPS 证书和反向代理行为正确；证书生命周期由 NPM 管理。
5. `X-API-Key` 能经 NPM 正确转发；无效或缺失 Key 无法访问受保护 API。
6. API 不绕过 NPM 暴露到公网，容器及 API 的安全边界符合部署要求。
7. 验收过程不停止或重启未经授权的现有服务，不干扰历史行情采集任务。

项目 CI 的容器构建和隔离冒烟测试属于软件证据；NPM 域名、证书、外部网络和公网访问检查属于目标部署环境验收，不能用源码检查代替。

## 6. 变更、测试与合并规则

- 纯文档变更：完成内容审查、链接/路径核对和必要的格式检查后，可直接合并，不必等待完整回归测试。
- 代码、依赖、Dockerfile、Compose、CI、迁移或部署行为变更：按影响范围执行必要的静态检查、定向测试或容器验证；不得把未执行的检查描述为通过。
- 完整回归测试集中在功能批次完成或发布候选冻结后执行，不要求每个小改动都重复运行全量回归。
- 即使是文档变更，如果改变了生产操作步骤或安全约束，也必须进行人工语义审查，避免文档诱导危险操作。
- PR 可并行开发，但必须审查改动范围、冲突和验证证据后再合并到对应版本主分支。

## 7. 版本与分支适用性

以上规则对 `main` 主线及其所有短期功能分支长期有效。后续版本如需变更原则，必须明确记录变更原因、适用版本和迁移方式，不得在单个功能分支中悄然偏离。


## 8. 按影响范围审查，避免重复审查

- 每次变更以本次实际修改内容及其直接、间接影响范围为审查边界。
- 已经审查且未被本次改动影响的代码，不重复进行无目的的全面审查；可引用既有审查结论和验证证据。
- 只有当本次改动改变了既有代码的行为、接口、依赖、数据流、调用关系或运行条件时，才重新审查受影响部分。
- 发现新的风险线索、缺陷证据或上下文变化时，必须重新打开相关审查范围；“以前审查过”不能成为忽略新风险的理由。
- 审查记录应标明本次改动范围、受影响模块、复用的既有结论，以及新增风险和处理结果，避免不同阶段重复做相同工作。

## 9. 按改动范围测试，完整回归只用于发布候选

- 局部修改优先执行与改动直接相关的单元测试、集成测试、静态检查或容器验证，不因小范围变更反复运行全量回归。
- 同一批次内可合并测试执行；已有且仍适用的测试结果可以复用，不重复运行没有新增价值的检查。
- 只有在最终发布候选版本冻结后，才执行完整的发布回归测试，并记录候选提交 SHA、测试范围、结果和未解决问题。
- 不得为了减少测试而省略本次变更必需的定向验证；不得将未执行、被取消或仅部分执行的测试报告为通过。
- 发生影响面扩大、共享组件变更、依赖升级、接口/数据契约变化或多个分支整合时，应相应扩大测试范围。

## 10. 质量门槛按风险提升，不因减少重复而降低

- 减少重复审查和重复测试，不代表降低代码质量、安全标准或发布门槛。
- 涉及身份认证、授权、密钥、网络暴露、容器权限、敏感信息、输入边界等安全事项时，必须检查完整的相关信任边界和调用链。
- 涉及行情数据正确性、任务状态一致性、并发/幂等、事件序列、数据持久化或数据丢失风险时，必须扩大到相关上下游流程、异常路径和兼容性检查。
- 涉及数据库 schema、迁移脚本、锁、事务、数据格式或持久化行为时，必须检查迁移前后兼容性、失败回滚/恢复行为（仅限必要的迁移安全性验证，不扩展为备份/隔离恢复交付要求）、并发影响及现存数据风险。
- 涉及 Dockerfile、Compose、CI、网络、卷、端口、反向代理或生产部署时，必须检查实际容器配置、服务依赖、权限、网络可达性和升级/回退影响。
- 高风险改动不能仅依赖局部单元测试；应按风险增加集成测试、容器测试、配置检查或人工审查。生产操作仍须遵守单独授权原则。

## 11. Docker 开发测试环境与 Linux 生产部署环境

- Docker 容器是项目 Python 应用、依赖、编译和自动化测试的主要且统一环境；不得要求在宿主机原生安装 Python 来运行项目或执行项目测试。
- 生产部署运行环境为 Linux 宿主机上的 Docker Engine 与 Docker Compose。Linux 宿主机负责容器编排、持久化卷、网络和服务生命周期管理，应用本身运行在容器内。
- CI 可使用 Linux Runner 作为 Docker 编排宿主机，但项目编译、依赖检查、pytest 和应用冒烟测试必须在 Docker 容器/镜像中执行。
- 不单独建立或验收 Windows 原生应用运行、原生 Python 测试或 Windows 回归矩阵。Windows 可作为开发者操作 Docker 的客户端环境，但不构成项目生产运行目标。
- 发布验收必须验证 Linux Docker 部署环境中的镜像、Compose、持久化、网络、安全配置和服务健康行为；不得以 Windows 原生测试替代。

## 12. 消除重复工作与复用既有成果

- 开始开发前先检查版本计划、任务清单、代码实现、API/数据模型、已有测试和历史提交，确认目标功能是否已经实现、部分实现或正在其他分支开发。
- 已经完成且满足当前验收要求的功能，不得再次从头开发或另建重复实现；应优先复用、扩展或修复既有实现。
- 同一需求不得在不同模块、分支或脚本中重复建设功能相同但行为不一致的实现。确有必要保留多个实现时，必须说明边界、调用关系和维护责任。
- 开发前识别可复用的公共服务、工具、数据模型、配置和测试夹具；优先复用已有组件，避免重复造轮子。
- 并行分支开始工作前应划分文件/模块所有权和任务边界；合并前检查是否出现重复实现、重复依赖、重复配置或重复文档。
- 对已经完成的任务、已经通过且仍适用的验证、已经审查的代码和已经提交的文档，不重复执行相同工作；只有需求变化、风险变化或出现新证据时才重新处理。
- 发现重复功能时，先确认现有实现及兼容影响，再决定复用、合并或替换；不得未经评估删除已有调用契约。


## 12. Mainline branch and CI policy

- `main` is the sole integration and release-source branch.
- V1.1.0 uses the fixed reusable work-branch pool: `work/v1.1.0-market-data`, `work/v1.1.0-scheduler`, `work/v1.1.0-research-api` and `work/v1.1.0-ops-release`. Keep module ownership separate, synchronize with `main` before each work batch, and merge focused reviewed PRs into `main`.
- Reuse the four work branches after merges; do not create one-off task branches or permanent `dev-<version>` branches. Keep legacy divergent branches as audit references until explicitly reviewed; do not merge their histories wholesale.
- Do not force-push or rewrite shared work-branch history. Synchronize branches without losing unique unmerged changes.
- Do not trigger CI or full automated regression during active feature development. After all planned V1.1.0 features are complete and frozen, manually trigger the consolidated CI/release gates against the exact candidate SHA.
- Never report tests or CI as passed unless they were actually executed and the results were observed.

## 13. Revised two-version delivery strategy (authoritative)

The project now uses one consolidated functional-delivery version followed by one dedicated non-functional optimization version. This section supersedes earlier multi-version sequencing wherever they conflict.

- **Functional delivery: V1.1.0.** Keep the current V1.1.0 integration line and consolidate all remaining product capabilities into this one version. This includes the unfinished V1.1 research/automation work and the previously deferred V1.2/V2 functional scope: complete historical backtest workflows, simulation-only order and fill lifecycle, multi-strategy cash/position/accounting ledger, transaction costs, portfolio aggregation and risk controls, corporate-action/T+1 correctness, point-in-time/no-lookahead protections, reproducible results and user-facing APIs/operations needed to use these capabilities. No brokerage connection, real account access or live order execution is introduced.
- **Non-functional optimization: V1.2.0.** After the functional version is frozen and accepted, use a separate version for broad performance optimization, throughput/scaling and concurrency-capacity improvements, advanced security hardening, long-duration stability/soak and capacity work, backup/checksum/restore and isolated-recovery acceptance, and production rollback rehearsal/runbooks.
- **No separate V1.3/V2 feature train is planned under this strategy.** The former V1.2 performance/reliability items and V2 backtest/simulation/accounting feature items are reassigned as above; do not continue developing them as independent release trains.

### Non-functional deferral does not waive minimum correctness or safety

The functional version must still meet baseline production-quality requirements: authentication and authorization, secret-safe handling, safe input validation, no unintended public exposure, non-root/container safety defaults, database transaction and migration integrity, deterministic calculations, point-in-time/no-lookahead correctness, idempotency, race-free state transitions, bounded resource use, actionable error handling, and protection against data corruption or loss. Known critical/high security defects and correctness defects are release blockers. The later optimization version is for deeper hardening and measured capacity/stability improvements, not for repairing knowingly unsafe fundamentals.

Concurrency capacity and throughput scaling may be deferred; concurrency correctness (locking, leases, transaction isolation, idempotency, duplicate execution prevention and safe shutdown) remains part of functional correctness. Performance tuning may be deferred, but obviously unbounded queries, uncontrolled memory growth and pathological resource use must not be shipped.

Existing backup Manifest, backup/restore implementations, maintenance jobs, configuration, tests and recovery utilities must be preserved and kept compatible. Their comprehensive operational acceptance, isolated recovery exercise and measured RTO/RPO may move to V1.2.0; this does not authorize deleting code/data or performing production backup/restore without explicit approval. Likewise, a full production rollback rehearsal may move to V1.2.0, while the functional release must retain a documented safe upgrade/rollback path and must not knowingly introduce irreversible migrations.

### Development and acceptance sequence

1. Continue all remaining functional work on the existing main integration line and its reusable module branches; update the version scope rather than creating parallel release trains.
2. Finish and integrate backtest, simulation and multi-strategy accounting capabilities alongside market-data automation, scheduler, research APIs and alerts.
3. Add and maintain focused tests as features are developed, but follow the established feature-freeze policy: do not run CI or full regression during active development; run the consolidated Docker-based acceptance once the complete V1.1.0 feature set is frozen on the exact candidate SHA.
4. Only after V1.1.0 functional acceptance, open the V1.2.0 non-functional optimization phase and execute its performance, concurrency-capacity, security-hardening, stability, backup/recovery and rollback work.
5. The single project-wide production rollout remains gated on the required release and operator approvals. Deferring the non-functional program does not mean the functional candidate is automatically approved for production.