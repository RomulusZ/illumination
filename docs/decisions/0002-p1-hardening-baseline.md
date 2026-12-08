# 0002：P1 遗留加固基线（会话、Intent、通知、调度）

- 状态：Accepted
- 日期：2026-12-08

## 背景

P0 完成 27 个节点后仍有三项已声明的偏差：认证会话存于进程内存（重启即失效）、
Intent 只生成瞬态 ID 不落库、提醒只是 artifact 计划产物且调度器未接入应用生命周期。
P1 以"遗留加固"为唯一主题，不引入执行器、审计、预算等新子系统。

P0 开工时要求的基线 ADR 未落文件（时钟偏差、提醒上限等实际冻结在
`config/settings.py` 与 `docs/implementation-todo.md`），本 ADR 起恢复
"基线决策必须落 ADR"的约束。

## 决策

1. **会话持久化到 PostgreSQL `sessions` 表**：只存 token 的 SHA-256 哈希，不存明文；
   携带 `user_id`、`expires_at`、`revoked_at`、`created_at`；默认有效期 7 天，可配置。
   Redis 保持可选缓存定位，P1 不引入。
2. **Intent 落库**：新增 `intents` 表，创建即持久化并归属当前用户；
   API 不再返回瞬态 ID，跨用户读取一律 404。
3. **通知走 outbox + Port**：新增 `notification_outbox` 表
   （`dedupe_key` 唯一、状态 pending/sent/failed/skipped），提醒任务写 outbox；
   新增 `NotifierPort`，首个适配器为 webhook（URL 可配置，测试 mock 网络）。
   未配置通道时保持 pending 并显式记录原因，不虚报送达。
4. **调度器接入 FastAPI lifespan**：`illumination_scheduler_enabled` 默认 false，
   生产显式开启；启动/关闭成对出现，测试不启动真实调度循环。
5. P0 已冻结口径不变：时钟偏差 clamp_and_warn、日界 04:00、每日提醒上限沿用配置。

## 替代方案

- **Redis 会话**：读写快，但引入新的强依赖与持久化语义，超出"加固"范围。
- **仅内存 outbox + 日志通知**：无法重启恢复，也不构成真实通道，违背验收口径。
- **调度器独立进程**：部署简单但 P1 无需多进程拓扑，lifespan 接入已足够。

## 后果

- 正面：重启后会话与 Intent 可恢复；提醒可追踪、可重试、不虚报；调度生命周期可测试。
- 负面：新增三张表与迁移；webhook 配置错误会表现为 failed 状态，需要运营关注。
- 约束：token 明文不得入库或进日志；outbox 只追加状态迁移，不覆写历史记录。

## 失效条件

- 会话需要跨实例高频失效广播或毫秒级读取，PostgreSQL 成为瓶颈；
- 通知需要多通道（邮件、IM）复杂路由，单 webhook 不再够用；
- 调度需要多实例互斥执行，单进程 lifespan 语义不再成立。
