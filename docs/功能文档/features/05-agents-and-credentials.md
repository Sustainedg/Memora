# F-05 Agent、凭证与受限 REST/MCP 接入

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
让每个需要独立知识库的 AI 智能体拥有独立身份、独立私有 Project 和最小权限工具；支持凭证签发/轮换/撤销、禁用/启用、受限 REST 与 Streamable HTTP MCP 接入；禁止 Agent 使用人类 JWT、通用代理或直连上游引擎。

## 用户角色与前置条件
- Workspace 用户创建 Agent、管理凭证、禁用/启用；
- Agent 客户端使用独立 Bearer 凭证；平台已配置可访问地址（远程需 `MEMORA_MCP_ORIGIN`）；引擎映射已同步。

## 正常流程
1. 创建：`POST /api/workspace/agents`，body `name` + `request_id`（UUID，幂等）。平台在同一工作区锁/事务内创建 Agent 与 `agent_private` Project（名称 `Agent · <name>`），返回 `{id, project_id}`；相同请求返回原绑定，改名重放 409。
2. 签发凭证：`POST /api/workspace/agents/{agent_id}/credentials`，可选 `expires_at`；响应只显示一次明文 secret，含 `key_prefix` 与凭据 ID；`Cache-Control: no-store`。同一 Agent 可持有多条凭证。
3. 轮换：`POST /{agent_id}/credentials/{credential_id}/rotate`，同一事务撤销指定旧凭证并签发新凭证；未指定有效期沿用原期限。
4. 撤销：`DELETE /{agent_id}/credentials/{credential_id}`；禁用：`POST /{agent_id}/disable` 立即撤销全部凭证；启用：`POST /{agent_id}/enable`（要求活动项目和可用目录），需重新签发凭证。没有 Agent 硬删除入口。
5. 连接：
   - 客户端配置 Streamable HTTP 地址 `http(s)://<平台>/mcp/agent`，Bearer 凭证只放 `Authorization` 头或客户端密钥管理器，不放 URL/提示词/工具参数/笔记/已提交配置。
   - 为每个 Agent 使用独立客户端进程/配置/容器与独立凭证；不要多个 Agent 共用同一工具列表。
6. 工具调用：先 `list_projects` 获取可见项目与权限（access: read/write/delete）；其余工具显式传平台 `project_id`。

### 可用工具与 REST

| 能力 | MCP 工具 | REST（前缀 `/api/agent/v1/projects`） |
| --- | --- | --- |
| 发现项目 | `list_projects` | `GET /`（项目列表） |
| 列表预览 | `list_notes` | `GET /{project_id}/notes` |
| 读取 | `read_note(path)` | `GET /{project_id}/notes/{path}` |
| 创建 | `create_note(path, content)` | `POST /{project_id}/notes?path=` |
| 更新 | `update_note(path, content, expected_sha256)` | `PUT /{project_id}/notes/{path}` |
| 删除 | `delete_note(path, expected_sha256)` | `DELETE /{project_id}/notes/{path}?expected_sha256=` |
| 单项目搜索 | `search_notes(q, mode)` | `GET /{project_id}/search` |
| 联合搜索 | `search_projects(project_ids, q, mode)` | `POST /search` |
| 图谱 | `get_graph` | `GET /{project_id}/graph` |
| 导出/附件 | — | `GET /{project_id}/export`、`GET /{project_id}/attachments/{path}` |

## 业务规则与状态转换
- Agent 状态：`active` / `disabled`。认证每次查库：凭证未撤销、未过期、Agent active；状态变化立即影响请求。
- 私有 Project 归属唯一：`owner_agent_id` 唯一且复合外键同 Workspace；归档前必须先禁用对应 Agent；恢复保留原 ID、目录和禁用状态。
- Agent 默认只能访问自己的 `agent_private` 项目；可额外获得同 Workspace `workspace_shared` 项目的显式授权（见 F-06）。不能访问 `user_private` 或他人私有项目。
- Agent 不能管理 Project 生命周期、可见范围、配置或授权；不能传 `default_project`、`all_projects`、上游 external ID 或 `workspace_id/agent_id` 绕过平台 ID。
- 写操作沿用 SHA-256 冲突检查；当前未开放 Agent 移动笔记；写/删记录审计（文件系统与审计不能跨系统原子提交，操作后记录成功/失败）。
- MCP：使用官方 Python SDK（固定版本 1.30.0），无状态会话管理器；`POST /mcp/agent` 逐次验证 Bearer，传给 SDK 前移除 `Authorization`、`Cookie`；工具表只含静态说明与应用方法；参数由 SDK Schema + 严格 Pydantic 校验；GET 不提供事件流；请求体上限 4 MiB；默认 Host 限本机，远程需 `MEMORA_MCP_ORIGIN` 匹配 Origin/Host。
- 能力结果成功时在 `structuredContent.result` 并附 JSON 文本；失败看 `isError` 和文本消息。

## 权限与异常行为
- **401**：无/错凭证、误带两个 `Bearer`、过期、撤销、Agent 禁用。
- **403 / 421**：Origin/Host 与公开 HTTPS 地址不一致；检查 `MEMORA_MCP_ORIGIN` 与反代 Host 保留。
- **404**：`project_id` 不可见/不存在/已归档；必须来自当前连接 `list_projects`，不能用上游 UUID/名称/`memory://`。Agent 对无权对象统一 404。
- **409**：写入版本冲突；索引映射未就绪先同步；迁移未决/切换维护中写操作。
- **405 / 406**：用 GET 访问 MCP 或客户端不支持 Streamable HTTP；仅 POST，接受 JSON 与 SSE。
- **413**：MCP 请求体超 4 MiB；**422**：查询带范围字段或参数非法。
- 禁止 Agent 调用人类接口、`/api/memory` 通用代理、上游 BM 端口/目录；不把用户 JWT、数据库连接串、模型密钥传给 Agent。

## 可验证验收标准
- 创建 Agent 自动生成唯一私有 Project；重复 request_id 返回原绑定，改名重放 409。
- 两个 Agent 同路径笔记写/读/搜索/图谱互不可见；跨 Workspace 猜 ID 被拒；对用户私有项目被拒。
- 禁用后全部凭证立即 401；撤销单条仅影响该条；轮换后旧凭证失效、新凭证可用；启用需新凭证。
- 拒绝发生在文件、检索和上游调用之前（测试监控根目录与上游入口）。
- 共享项目无 write 不能创建/编辑/移动；无 delete 不能删除；授权撤销对新请求立即生效。
- 真实 HTTP MCP 客户端可完成连接、发现、读写、联合搜索；错误 Origin/Host 被拒；4 MiB 限制生效。

## 相关实现与验证
- 架构/决策：`../architecture.md` 第 2 节、`../security.md`、[ADR-0003](../../decisions/0003-agent-private-projects.md)、[ADR-0005](../../decisions/0005-agent-search.md)；仓库 `../agent-mcp.md`（客户端配置教程）。
- 代码：`api/agents.py`、`api/agent_memory.py`、`api/agent_mcp.py`、`application/agents.py`、`application/agent_memory.py`、`domain/agents.py`、迁移 `0005_agents`。
- 测试：`tests/test_app.py`（PrivateAgentTests、StreamableMCPTests）、`tests/test_scoped_search.py`、`tests/test_migrations.py`、`frontend/tests/agents.test.ts`。
