# docs/agents.md — Illumination Agent 操作手册与项目地图

> 读者：编码 Agent 与新加入的工程师。
> 关系：根 `AGENTS.md` 是常驻硬约束；本文是按需阅读的详细版。
> 冲突优先级：代码与测试 > 根 `AGENTS.md` > 本文 > 其他文档。
> 当前状态：骨架阶段；工程基建与最小规划切片已落地。

## 0. 怎么用本文

1. 接到任务先读 §1、§2，理解项目定位与术语。
2. 动手前读 §3、§4、§8，确认分层、Port 与测试方式。
3. 交付前对照 §10 的完成定义。

## 1. 项目背景

- **目标**：提供一套可直接复制到新业务项目的 Agent Harness 骨架。
- **输入**：`RunRequest`（目标、上下文、步骤上限）。
- **当前输出**：`RunResult` 与 `plan.json`。
- **非目标**：骨架阶段不内置业务领域，不产生真实副作用，不承诺预算/HITL/审计已完成。
- **核心判据**：能用代码判定的写成代码；只有真正需要判断的才交给模型。

### 1.1 当前落地状态

| 资产 | 状态 | 位置 |
|---|---|---|
| 六层包骨架 | 已落地 | `src/illumination/` |
| 分层 import 检查 | 已落地 | `lint/arch_checker.py` |
| Settings 与启动校验 | 已落地 | `src/illumination/config/settings.py` |
| LLM Port + OpenAI 兼容适配器 | 已落地 | `types/ports.py`、`repo/llm_adapter.py` |
| 规划服务与结构化输出校验 | 已落地 | `service/planning.py`、`service/llm_structured.py` |
| LangGraph 最小图 | 已落地（plan → finalize） | `runtime/pipeline.py` |
| Artifact store | 已落地（本地文件） | `repo/file_artifact_store.py` |
| 目标与执行侧持久化 | 已落地（users/goals/goal_versions/goal_metrics/cycles/actions/evidences/reviews/idempotency_keys/sync_ops/sessions/intents/notification_outbox；认证已切换持久会话） | `repo/db.py`、`repo/models.py`、`repo/sql_session_store.py`、`alembic/` |
| 仓储 Port 与 SQL 适配器 | 已落地（Intent/Goal/Cycle/Evidence/Review/NotificationOutbox + UnitOfWork） | `types/ports.py`、`repo/sql_repositories.py` |
| 业务日期、周期窗口与时钟偏差 | 已落地 | `service/time_rules.py` |
| 就绪度 L0–L3 与停锁规则 | 已落地 | `service/readiness.py` |
| 目标锁定与版本快照 | 已落地（L3 校验、名额、append-only v1） | `service/goal_lifecycle.py` |
| Goal 撤回、暂停与收口 | 已落地（24h 窗口、暂停/恢复、8 态迁移、显式收口原因） | `service/goal_closure.py` |
| 入口对话结构化输出 | 已落地（8 推进轮、识别/三问/回述/摘要、注入隔离） | `service/intake.py` |
| Intake LangGraph 子图 | 已落地（intake → readiness → recap → lock、指针化 checkpoint、恢复不新增轮次） | `runtime/intake_graph.py` |
| Cycle 计划与激活 | 已落地（frozen → active、单 active、14 天窗口） | `service/cycle_service.py` |
| 动作计划与完成 | 已落地（绑定观测项、重复完成幂等） | `service/action_service.py` |
| 证据提交与幂等 | 已落地（manual/candidate/confirmed、双通道去重、仅 confirmed 计数） | `service/evidence_service.py` |
| 离线补传与逐字段裁决 | 已落地（仅证据/动作完成、时钟策略、重放去重、冲突不覆盖） | `service/offline_sync.py` |
| 周期评估与收口 | 已落地（1 天宽限、主指标按日聚合、显式判定口径、append-only Review） | `service/review_service.py` |
| FastAPI 应用与认证 | 已落地（健康检查、邀请码登录、Cookie+CSRF/Bearer、统一错误映射；PostgreSQL 持久会话：token 哈希存储、重启不失效、登出撤销、TTL 可配） | `runtime/app.py`、`ui/api/` |
| Intent / Goal API | 已落地（Intent 持久化与按 ID 读取、就绪度、幂等锁定、当前版本查询、24h 撤回、归属隔离） | `ui/api/goals.py` |
| Cycle / Action API | 已落地（单元创建/激活/当前查询、动作创建/幂等完成、归属隔离与服务端完成时间） | `ui/api/cycles.py` |
| Evidence / 离线同步 API | 已落地（证据提交、confirmed 计数、离线包同步；Idempotency-Key 与 client_op_id 双通道、时钟钳制/拒绝逐字段可见） | `ui/api/evidence.py` |
| Review / Goal 收口 API | 已落地（active → closing → reviewed、判定口径显式注入、Goal 状态迁移与终态/历史版本读取、评估后只读） | `ui/api/reviews.py` |
| Agent SSE 接口 | 已落地（start/done/error/resync 统一事件、done 恰好一次、失败不发送 done、正文只落 artifact、线程按会话隔离） | `ui/api/agent.py` |
| 幂等周期任务 | 已落地（到期收口、Review 待办、提醒上限；job_run_id 按小时窗口推导，同窗口重复无新增副作用，失败返回稳定 error_code；调度器默认关闭，`ILLUMINATION_SCHEDULER_ENABLED` 开启时由 FastAPI lifespan 启动/成对关闭） | `runtime/jobs.py`、`runtime/app.py` |
| 通知 outbox 与投递 | 已落地（`dedupe_key` 幂等、pending/sent/failed/skipped、单 webhook 适配器、只读 `GET /api/v1/notifications`；未配置通道显式 `skipped` + `channel_not_configured`，不虚报送达；无多通道与多实例调度） | `runtime/jobs.py`、`repo/webhook_notifier.py`、`ui/api/notifications.py` |
| P1 基线决策 | 已登记（ADR 0002：会话持久化、Intent 落库、通知 outbox、调度生命周期） | `docs/decisions/0002-p1-hardening-baseline.md` |
| P1 遗留加固计划 | 已全部落地（P1-01–P1-07 完成；E2E 见 `tests/e2e/test_p1_hardening.py`） | `docs/implementation-todo.md` §8 |
| CLI | 已落地（`run`） | `ui/cli.py` |
| 执行器 / 预算 / 审计 / HITL / 沙箱 | 未实现 | 见路线图 |

### 1.2 路线图

| 阶段 | 范围 | 验收标准 |
|---|---|---|
| M0 骨架 | 六层结构、工具链、CI、最小规划切片 | 所有质量门通过 |
| M1 执行层 | 工具 Port、执行节点、失败分类 | 每步可执行、失败可分类、产物可回放 |
| M2 运行层 | 预算计量、审计账本、checkpoint | 预算写入产物；中断可恢复 |
| M3 人工门 | HITL 中断与审批载荷 | 恢复不新增对话轮；审批不改数值 |
| M4 隔离层 | 沙箱与 conformance | 未知输入不拖垮编排层 |

## 2. 领域词汇表

| 术语 | 含义 | 代码对应 |
|---|---|---|
| Harness | 承载 Agent 的工程外壳：编排、契约、预算、审计、UI | 全仓库 |
| Run | 一次目标执行 | `RunRequest`、`RunResult`、`RunState` |
| Plan | 有界、结构化的步骤序列 | `RunPlan`、`PlanStep` |
| Step Outcome | 单步观察结果 | `StepOutcome`、`StepStatus` |
| Artifact | 落在状态之外的产物 | `ArtifactRef`、`ArtifactStorePort` |
| Port | Service 依赖的外部能力接口 | `types/ports.py` |
| Adapter | Port 的具体实现 | `repo/` |
| 组合根 | 唯一实例化适配器并完成注入的位置 | `runtime/composition.py` |
| 结构化输出 | 模型返回的、经 schema 校验的 JSON | `service/llm_structured.py` |
| partial | 有产出但未完成全部步骤的诚实状态 | `RunStatus.PARTIAL` |
| 稳定错误码 | 供程序分支的 `snake_case` 常量 | `*.code` |

## 3. 分层契约（摘要）

唯一允许的方向：`Types → Config → Repo → Service → Runtime → UI`。

- `service` 不 import `repo`；通过 ports 注入。
- `ui` 不 import `repo`；run 走 runtime。
- `runtime` 允许 import `repo` 与 `service`，是唯一组合根。
- `types` 不依赖任何其他层。
- 完整规则与 ARCH 编号见 [architecture/boundaries.md](architecture/boundaries.md)。

## 4. Port 与 Adapter

新增外部能力的三步：

1. 在 `types/ports.py` 定义 `Protocol`，只使用领域类型与基本类型。
2. 在 `repo/` 实现 Adapter；I/O 异常转成 `RepoError` 子类，保留异常链。
3. 在 `runtime/composition.py` 装配；Service 通过参数接收 Port。

禁止：

- 在 Service 内实例化 Adapter；
- 在模块顶层创建全局客户端；
- 让 Port 暴露 `httpx`、数据库连接、`Settings` 或图状态类型。

## 5. 运行时契约

### 5.1 图

```text
START → plan → finalize → END
```

- `plan`：调用 `service.planning.plan_run`；领域错误转 `failed`。
- `finalize`：写 `plan.json`；存储失败转 `failed`。
- Intake 子图按 `intake → readiness → recap → lock` 路由；未就绪为 `stopped`，模型或锁定失败为 `failed`，只有完成锁定才是 `locked`。
- Intake checkpoint 只保存 ID、摘要、状态与 `ArtifactRef`；输入、模型输出、就绪度和回述正文均落 artifact，按 thread 恢复时不重新调用模型。
- 节点返回值是状态增量，不是完整状态。
- 新增并行字段时必须声明 reducer；同 key 不同值抛错。

### 5.2 状态

- 只放契约对象、摘要与指针；正文落 artifact store。
- 时间来自 `ClockPort`。
- 一个节点只负责一类职责；不要在图节点里写领域规则。

### 5.3 错误

- Service 抛 `IlluminationError` 子类，带稳定 `code`。
- Repo 抛 `RepoError` 子类；不抛业务异常。
- Runtime 把可分类错误转成 `RunResult.error_code`，未知错误 fail closed。
- UI 只输出稳定错误码与可安全显示的说明，不输出 traceback。

## 6. 数据契约

当前契约：

| 模型 | 文件 | 约束 |
|---|---|---|
| `RunRequest` | `types/plan.py` | `objective` 非空；`max_steps` 1–32 |
| `PlanStep` / `RunPlan` | `types/plan.py` | 步骤非空；`step_id` 唯一 |
| `RunResult` | `types/plan.py` | `finished_at ≥ started_at` |
| `ArtifactRef` | `types/common.py` | `sha256` 为 64 位小写十六进制 |
| `LocalDateRange` | `types/common.py` | 本地日期闭区间；`end_date ≥ start_date`；`days` 含首尾 |
| 领域枚举 | `types/enums.py` | Goal 8 态与收口原因、Cycle 4 态、Evidence 通道/状态、Readiness L0–L3、CycleResult、StageDecision、Goal/Metric 词汇；取值与 DDL 一致 |
| `Intent` / `Goal` / `GoalVersion` / `Metric` | `types/goal.py` | Intent 创建即落库并归属当前用户，请求体禁止注入 `user_id`；版本只追加；Goal 状态迁移携带显式收口原因；1 主 + 2 辅槽位唯一；advance 必须有期限；基线三态与目标形态由代码校验 |
| `GoalSnapshot` | `types/goal.py` | 当前 Goal 与当前不可变版本的组合读取契约 |
| `Cycle` / `Action` / `Evidence` / `Review` | `types/execution.py` | 周期左闭右开；动作必须绑定 `metric_key`；证据来源与 `captured_at` 必填、candidate 仅设备来源且需 `external_id`；Review 两种 scope 字段互斥 |
| `IdempotencyRecord` / `SyncOpRecord` | `types/execution.py` | 幂等记录只存证据指针；离线账本按 `(user_id, client_op_id)` 去重 |
| `NotificationOutbox` | `types/execution.py` | `dedupe_key` 唯一；状态 pending/sent/failed/skipped；通道目前仅 webhook；未配置通道显式 `skipped` + `channel_not_configured` |
| `OfflineOperation` / `OfflineOperationResult` | `service/offline_sync.py` | 只应用证据与动作完成；逐字段给出 accepted/rejected/conflict 与原因码 |
| `CycleReviewRule` / `CycleReviewResult` | `service/review_service.py` | 判定口径由模板显式注入；结果保留证据、数据点与动作计数快照 |
| `IntakeOutput` / `IntakeRecap` | `service/intake.py` | 识别、三问、回述与一行摘要均为闭合模型；仅成功输出计推进轮，最多 8 轮 |
| `IntakeGraphRequest` / `IntakeGraphResult` | `runtime/intake_graph.py` | 图输入正文只在 artifact 中持久化；结果只暴露终态、摘要、类型化就绪度与产物指针 |
| `AuthSession` / `LoginRequest` / `LoginResponse` | `types/auth.py` | `user_id` 由服务端会话生成；登录请求禁止额外字段，邀请码使用 `SecretStr` |
| `LLMRequest` / `LLMResponse` | `types/llm.py` | 消息非空；usage 非负 |

约定：

- 模型类不加 `Model` / `Schema` / `DTO` 后缀。
- 字段 `snake_case`；标识写清对象：`run_id`、`step_id`、`artifact_id`。
- 布尔字段用 `is_` / `has_` / `can_` / `should_` 前缀。
- 时间字段用 `_at` / `_date`；路径用 `_path` / `_root` / `_dir`。
- 摘要用 `_hash` / `_sha256` / `_digest`。

## 7. 配置

- 所有环境变量只通过 `config.settings.Settings` 读取。
- 自定义变量前缀 `ILLUMINATION_*`；模型与追踪沿用 `OPENAI_*` / `LANGSMITH_*`。
- 生产环境缺少 `OPENAI_API_KEY` 必须启动失败。
- 数据库仅支持 PostgreSQL；开发库与测试库必须是不同 URL，否则启动失败。
- 测试用 `Settings(_env_file=None, ...)`，不读取开发者 `.env`。
- 禁止在日志、异常或 `repr` 中泄露密钥；使用 `SecretStr`。

关键变量：

```text
ILLUMINATION_ENV / ILLUMINATION_WORKSPACE_ROOT / ILLUMINATION_MAX_STEPS
ILLUMINATION_DATABASE_URL / ILLUMINATION_TEST_DATABASE_URL
ILLUMINATION_INVITE_CODES / ILLUMINATION_AGENT_MODE
ILLUMINATION_DAY_CUTOFF / ILLUMINATION_LATEST_START_TIME
ILLUMINATION_CLOCK_SKEW_STRATEGY / ILLUMINATION_CLOCK_SKEW_LIMIT_MINUTES
ILLUMINATION_SCHEDULER_ENABLED / ILLUMINATION_NOTIFICATION_WEBHOOK_URL
OPENAI_API_KEY / OPENAI_BASE_URL / ILLUMINATION_MODEL_MAIN
ILLUMINATION_HTTP_TIMEOUT / ILLUMINATION_HTTP_MAX_ATTEMPTS
ILLUMINATION_RUN_TOKEN_BUDGET / ILLUMINATION_CALL_TOKEN_BUDGET
LANGSMITH_TRACING / LANGSMITH_API_KEY / LANGSMITH_PROJECT
```

## 8. 测试

- 默认 mock LLM 与网络，不做真实调用。
- 数据库相关集成、迁移、并发与 E2E 测试使用隔离的 PostgreSQL 17 测试库，禁止 SQLite 回退。
- 时间用 `FakeClock`，不依赖真实时钟。
- 目录镜像源码；共享 fake 放 `tests/fakes.py`。
- 每条 ARCH 规则至少一个合法、一个违规用例。
- 详细规范见 [conventions/testing.md](conventions/testing.md)。

```bash
uv run pytest
uv run pytest tests/runtime/test_pipeline.py -q
uv run pytest tests/arch/test_arch_checker.py
uv run alembic upgrade head   # 使用 ILLUMINATION_DATABASE_URL
```

## 9. 工作流

1. 读 `AGENTS.md` 与本文。
2. 把任务拆成可验收小步。
3. 先写失败测试，再写实现。
4. 自检：`arch_checker` → `ruff check` → `ruff format --check` → `mypy` → `pytest`。
5. 交付：改了什么 / 为什么 / 怎么验证 / 风险与回滚。

### 9.1 自动提交与推送（硬约束）

每个节点完成后的固定流程，不得省略或乱序：

1. **生成提交信息**：`<type>(<scope>): <summary>`，正文写清“为什么”，一个节点一条提交。
2. **跑质量门**：`uv run python lint/arch_checker.py`、`uv run ruff check .`、
   `uv run ruff format --check .`、`uv run mypy`、`uv run pytest`。
3. **全部通过才提交**：`git add <本节点明确修改的文件>`，检查 `git diff --cached` 后
   `git commit`；禁止 `git add -A`、禁止 `--no-verify`。
4. **自动推送**：`git push illumination branch_p0`；不 force push，不推其他分支。
5. **失败即停**：任一质量门、commit 或 push 失败，都不能声称“已完成/已提交/已推送”，
   需报告失败命令、关键输出与本地领先远端的提交数。

CI/CD 由 `.github/workflows/ci.yml` 承担：push 与 PR 都复跑同一组质量门，并启动
PostgreSQL 17 service 供迁移、仓储、幂等与 E2E 测试使用。本地通过后推送只是第一关，
推送后仍要确认 Actions 结果；若 CI 失败，按同一失败即停规则处理。

## 10. 完成定义

一个变更可交付，当且仅当：

- 分层方向未被破坏；
- 新行为有测试覆盖，失败路径也有断言；
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy`、
  `uv run pytest`、`uv run python lint/arch_checker.py` 全部通过；
- 公开契约变化同步更新测试与文档；
- 没有把未实现能力描述成已完成。
