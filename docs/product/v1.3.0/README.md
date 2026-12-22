# V1.3.0 专业股票研究与模拟交易系统

> 当前阶段：**V1.3.0 功能开发中**。13 个高保真页面原型已批准并通过 PR #605 合并到 main；历史功能分支代码已整合到 main，后续只在 main 开发，不创建新分支。模块级逐项进度以 [MODULE_PROGRESS.md](./MODULE_PROGRESS.md) 为后续开发追踪基线。正式代码审查、测试执行和完整 CI 延后至全部计划功能完成后集中进行。

## 版本目标

把现有 Stock 系统整理为供少量授权用户使用的 A 股研究与模拟交易平台，打通市场观察、图表分析、智能选股、个股研究、策略回测、模拟交易、模型训练与生命周期管理。

本次重新收敛范围的核心决定：

- 用户量少不等于单人模式，保留原有用户认证、账户、角色权限及用户数据隔离设计。
- 不做性能专项建设，不设置高并发、横向扩容、复杂缓存、分布式计算等目标。
- 不做海量用户高并发和规模化性能专项，但保留基本可用性、资源保护和异常处理。
- 不降低数据真实性、PIT、回测可信度、模拟资金账本、模型晋级/回滚和密钥保护要求。
- 本版本不接入真实券商下单；模拟交易与真实交易严格区分。

## 需求与设计文档

| 文档 | 内容 |
|---|---|
| [MODULE_PROGRESS.md](./MODULE_PROGRESS.md) | 13 个页面模块、横向正确性要求、剩余任务和后续开发顺序（当前逐模块执行基线） |
| [SCOPE_DECISIONS.md](./SCOPE_DECISIONS.md) | 用户规模、账户/权限边界和性能非目标 |
| [REQUIREMENTS_CHECKLIST.md](./REQUIREMENTS_CHECKLIST.md) | 全部功能需求 ID、验收要点与追踪状态 |
| [PRD.md](./PRD.md) | 产品定位、用户任务、完整功能需求 |
| [INFORMATION_ARCHITECTURE.md](./INFORMATION_ARCHITECTURE.md) | 导航、页面关系与核心对象 |
| [UI_DESIGN_SYSTEM.md](./UI_DESIGN_SYSTEM.md) | 视觉、布局、组件和交互规范 |
| [PAGE_PROTOTYPES.md](./PAGE_PROTOTYPES.md) | 页面清单、模块与交互细节 |
| [ACCEPTANCE_CRITERIA.md](./ACCEPTANCE_CRITERIA.md) | 原型评审和功能验收标准 |
| [USER_FLOWS.md](./USER_FLOWS.md) | 端到端业务流程 |
| [TECHNICAL_REQUIREMENTS.md](./TECHNICAL_REQUIREMENTS.md) | 系统边界、数据、正确性和工程约束 |
| [RELEASE_PLAN.md](./RELEASE_PLAN.md) | 设计评审、开发、测试和发布阶段 |
| [DEVELOPMENT_EXECUTION_RULES.md](./DEVELOPMENT_EXECUTION_RULES.md) | 需求冻结、工作流拆分、接口先行、质量门禁与完成定义 |
| [prototypes/index.html](./prototypes/index.html) | 可交互高保真原型 |

## 页面范围

1. 研究工作台（含全市场股票总览与查询）
2. 专业图表
3. 智能选股
4. 自选股
5. 个股研究
6. 策略实验室
7. 策略回测
8. AI 研究助手
9. 模拟交易
10. 模型管理中心
11. 智能预警
12. 数据中心
13. 系统设置

## 原型体验说明

打开 `prototypes/index.html`，通过左侧导航切换页面。原型中的行情、图表、模型状态和账户数据均为界面演示内容，不连接生产 API，不代表真实市场数据或真实绩效。

## 当前开发与验收门禁

- [x] 少量用户场景、原有账户/权限设计确认
- [x] 13 个页面高保真原型及信息架构批准（PR #605 已合并 main）
- [x] 历史 V1.3.0 功能分支代码整合至 main（不代表功能验收完成）
- [ ] 13 个页面全部生产功能与正常/空/错误/无权限状态完成
- [ ] 工作台、图表、选股和个股研究端到端验收
- [ ] 策略、回测、模拟交易端到端验收
- [ ] 模型训练、OOS 评估、候选隔离模拟、晋级和回滚验收
- [ ] 数据中心、预警通知和设置端到端验收
- [ ] 桌面优先布局及必要窄屏适配验收
- [ ] 全部功能完成后统一进行正式代码审查和修复
- [ ] 全部功能完成后补齐并执行必要测试、MySQL 迁移验证
- [ ] 集中执行一次完整 CI、集成回归和业务验收
- [ ] 全部验收通过后发布部署并清理分支

功能开发期间不做正式代码审查、不执行测试、不触发 CI；不连接或修改生产业务数据。所有模块的当前状态、缺口和推进顺序见 [MODULE_PROGRESS.md](./MODULE_PROGRESS.md)。
