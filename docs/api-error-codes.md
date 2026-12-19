# P0 已使用错误码清单

> 与 `ui/api/errors.py` 的运行时映射一一对应，由 `tests/api/test_openapi_contract.py` 强制同步。
> 所有错误响应统一为 `{"error": {"code", "message"}}`，不携带 traceback、密钥或内部细节。

## 领域错误码

| code | HTTP | 含义 |
|------|------|------|
| `authentication_required` | 401 | 缺少或无效会话凭证 |
| `invalid_invite_code` | 401 | 邀请码无效 |
| `csrf_validation_failed` | 403 | Cookie 会话写操作缺少有效 CSRF |
| `clock_skew_rejected` | 422 | 客户端时钟偏差超出允许窗口且策略为拒绝 |
| `goal_not_ready` | 409 | 就绪度未达 L3，禁止锁定 |
| `goal_quota_exceeded` | 409 | 主目标名额已满 |
| `intake_turn_limit_exceeded` | 409 | 入口对话推进轮次达到上限 |
| `goal_lock_rejected` | 422 | 目标或版本快照不合法，锁定被拒绝 |
| `goal_not_found` | 404 | 目标不存在或不属于当前用户 |
| `intent_not_found` | 404 | 意图不存在或不属于当前用户 |
| `goal_transition_rejected` | 409 | 非法目标状态迁移或缺少收口原因 |
| `cycle_not_found` | 404 | 单元不存在或不属于当前用户 |
| `cycle_activation_rejected` | 409 | 非法激活：非 frozen、已有 active 或提前超 14 天 |
| `cycle_review_rejected` | 409 | 未到期/未 closing/重复评估等非法收口 |
| `review_not_found` | 404 | 单元尚无评估记录 |
| `conversation_not_found` | 404 | 对话线程不存在或不属于当前用户 |
| `evidence_not_found` | 404 | 证据不存在 |
| `evidence_rejected` | 422 | 证据不合法：归属、周期状态或幂等冲突 |
| `action_not_found` | 404 | 动作不存在或不属于当前用户 |
| `action_rejected` | 422 | 动作状态或所属周期不允许完成 |
| `structured_output_invalid` | 502 | 模型结构化输出校验失败 |
| `planning_invalid` | 422 | 规划输入或计划结构不合法 |
| `configuration_invalid` | 500 | 运行配置缺失或不合法 |

## 协议级错误码

| code | HTTP | 含义 |
|------|------|------|
| `invalid_request` | 422 | 请求体/参数未通过 Pydantic 校验 |
| `not_found` | 404 | 未注册的路径 |
| `http_error` | 4xx/5xx | 其他框架级 HTTP 异常 |
| `internal_error` | 500 | 未分类内部错误，统一兜底 |
