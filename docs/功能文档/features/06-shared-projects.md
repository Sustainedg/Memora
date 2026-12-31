# F-06 共享项目与显式成员授权

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
允许同一 Workspace 内的用户创建独立 `workspace_shared` 项目，并按 Agent 逐一授予 `read` / `write` / `delete` 权限；支持发现、读写、搜索、撤权、归档恢复与审计，同时保证其他 Workspace 与未授权 Agent 不可见。

## 用户角色与前置条件
- 只有 Workspace 用户可创建共享项目、查看成员和变更授权。
- Agent 必须是同 Workspace 的活动 Agent；禁用 Agent 暂停访问，重新启用恢复未撤销授权。
- 共享项目为独立项目，**私有项目不可转换为共享项目**（`shared=true` 仅创建时指定）。

## 正常流程
1. 创建：`POST /api/workspace/projects` 指定 `shared=true`，创建无私有归属、无成员的 `workspace_shared` Project。
2. 查看成员：`GET /api/workspace/projects/{project_id}/members` 返回版本与本工作区 Agent 权限列表。
3. 授权：`PUT /api/workspace/projects/{project_id}/members/{agent_id}`，请求携带 `version` 与 `access`：
   - `none`：撤销（不存储为有效 grant，历史保留）。
   - `read`：允许项目发现、列表、读取、预览、图谱、单/多项目搜索等。
   - `write`：包含 read + 创建/编辑/移动笔记（移动当前尚未向 Agent 开放）。
   - `delete`：包含 write + 删除笔记；必须与 write 同时授予；撤销 write 同时撤销 delete。
4. 成员变更在同一事务递增 `Project.permission_version`；旧版本提交返回 409（`检查 Agent、项目状态和凭证有效期` 类冲突按接口 409）。
5. Agent 通过自有凭证发现被授权项目并执行授权动作。

## 业务规则与状态转换
- 权限是累积的：`read < write < delete`。发现接口只列出私有项目和被显式授权的共享项目。
- **授权生效与撤销语义**：单实例下成员变更与写操作共用 Workspace 锁；先获得锁并已通过授权的写可完成，撤销提交后新请求立即重新查库拒绝；已授权读取可完成。不缓存授权或共享内容。
- 归档共享项目：撤销所有有效 ProjectAgentGrant；恢复后不会自动授权，需重新授予。
- 禁用 Agent 暂停访问；重新启用恢复未撤销授权，但需重新签发凭证。
- 写权限检查后才调用 BasicMemoryAdapter；路径、笔记 ID、`memory://` 解析到的最终 Project 必须与已授权 `project_id` 一致。
- 联合搜索只接受显式 `project_ids`（1–32 不重复），整组授权后一次查询；结果保持引擎顺序、双编号匹配、按项目/路径去重；不返回无权项目标题/路径/关系。
- 授权审计：记录 grant、revoke、share、unshare、write、delete 的操作者与结果；不记录正文。
- 共享项目写写入仍采用 `expected_sha256` 乐观并发，冲突 409 不静默覆盖。

## 权限矩阵

| 主体与 Project | 发现 | 读取/搜索/图谱 | 创建/编辑/移动 | 删除笔记 | 管理 Project 或授权 |
| --- | --- | --- | --- | --- | --- |
| Workspace 用户（本 Workspace） | 可见 | 允许 | 允许 | 允许 | 允许 |
| Agent 对自身 agent_private | 可见 | 允许 | 允许 | 允许 | 禁止 |
| Agent 对其他 agent_private | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |
| Agent 对 user_private | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |
| 同 Workspace Agent 无授权 | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |
| 同 Workspace Agent 有 read | 可见 | 允许 | 拒绝 | 拒绝 | 禁止 |
| 同 Workspace Agent 有 write（无 delete） | 可见 | 允许 | 允许 | 拒绝 | 禁止 |
| 同 Workspace Agent 有 write + delete | 可见 | 允许 | 允许 | 允许 | 禁止 |
| 其他 Workspace 的 Agent | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |

## 权限与异常行为
- 未授权/跨 Workspace/已归档对 Agent 统一 404；旧版本成员更新 409；`delete` 不伴随 `write`、跨 Workspace Agent、禁用/不存在 Agent 被拒。
- 共享只读 Agent 所有写操作被拒；有 write 的 Agent 只能写授权 Project；不能通过搜索/图谱/导出/附件绕过。
- 共享项目读取结果、授权和 Agent 响应均禁止缓存。
- 切换引擎维护期间共享写入按维护状态拒绝 409；与恢复到恢复点不一致的写入不执行。

## 可验证验收标准
- 同 Workspace 多个 Agent 可访问共享项目；其他 Workspace Agent 即使猜中 ID 也被拒。
- 授权矩阵逐项测试：read 可读不可写，write 可写不可删，write+delete 可删；撤权后新请求被拒。
- 归档后所有授权失效且恢复后为空；禁用暂停、启用恢复未撤销授权。
- 搜索/图谱不返回未授权项目的标题、路径、结果或关系；跨项目含任一未授权 ID 整次拒绝。
- 并发写与撤权：先获锁写完成，撤销后新写被拒；在途请求受授权范围约束（测试记录）。
- 审计包含动作与操作者、结果，不含正文。

## 相关实现与验证
- 架构/决策：`../architecture.md`、`../security.md` 第 2 节、[ADR-0001](../../decisions/0001-project-authorization-boundary.md)、[ADR-0004](../../decisions/0004-shared-projects.md)、[ADR-0005](../../decisions/0005-agent-search.md)。
- 代码：`api/projects.py`（members 路由）、`application/agents.py`、`application/projects.py`、`domain/agents.py`、`infrastructure/db/models.py`（ProjectAgentGrant）、迁移 `0006_sharing`。
- 测试：`tests/test_app.py`、`tests/test_scoped_search.py`、`tests/test_migrations.py`、`frontend/tests/membership.test.ts`、`tests/test_app.py` 的 StreamableMCPTests。
