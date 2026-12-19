# ADR-0003 阶段二 Agent 私有项目

已采用。延续 [ADR-0001](0001-project-authorization-boundary.md) 的项目边界。共享授权留待阶段三。

## 创建与恢复

用户通过项目管理页或 `/api/workspace/agents` 创建 Agent。创建要求 Workspace 内唯一的 UUID 请求标识。相同请求返回原绑定，改名重放返回 409。Agent 与私有项目共享工作区生命周期锁，先准备受控目录，再将 Agent、Project、创建审计和 sync_pending 一起提交。单实例锁用于协调创建、启停、归档、恢复和凭证变更。数据库复合外键、归属唯一键和可见范围检查阻止跨工作区绑定、重复绑定和错误归属。SQLite 平台连接启用外键。

数据库失败且确认未提交时清理新建的空目录。进程在提交前硬中断仍可能留下空目录。配置发布失败保留已提交的绑定，启动时重发配置，用户通过项目同步确认上游映射。归档要求先禁用，恢复保留原 ID、目录和禁用状态。重新启用要求活动项目及可用目录，需重新签发凭证。没有 Agent 硬删除入口。

## 身份与授权

创建身份和签发凭证分开，避免重试创建时重复颁发。每次签发产生独立密钥，可同时持有多个。平台只存随机前缀、256 位随机秘密所构成令牌的 SHA-256 摘要及生命周期元数据。丢失签发响应时先查看前缀并撤销未使用的凭证。轮换在同一事务里撤销指定旧凭证并签发新凭证，未指定有效期时沿用原期限。禁用撤销全部凭证。每次认证从数据库检查状态、撤销和到期时间，再按 Agent、Workspace、平台项目 ID、项目状态和可见范围授权。撤销提交后的新请求立即失败，已通过检查的请求可完成。

提供受限 REST 和无状态 Streamable HTTP MCP。客户端不接触用户 JWT、上游端口或文件系统。发现接口仅列出本 Agent 的项目。读写、预览、图谱、导出和附件使用授权后的根目录。默认搜索扫描该目录，索引模式校验平台记录与上游映射后只发送单项目查询，取回相对路径再从该目录构造预览。没有任意代理、跨项目、向量或共享工具。生命周期和凭证操作随数据库事务记录审计。笔记变更在文件操作后记录成功或失败，文件系统和审计表无法原子提交。

## MCP 传输与工具

使用 [官方 Python SDK](https://github.com/modelcontextprotocol/python-sdk) 解析协议和管理传输，pyproject.toml 固定已验证的 1.30.0。该项目由 MCP 项目维护，升级前需复验协议和隔离用例。此仓库 Python 依赖没有独立锁文件，前端没有新增依赖。

每次应用启动创建一个无状态会话管理器。POST /mcp/agent 逐次验证 Agent Bearer，再从传给 SDK 的请求头移除 Authorization 和 Cookie。工具通过单次请求上下文取得 ActorContext，工具表只保存静态说明和应用方法。显式参数由 SDK JSON Schema 与严格 Pydantic 模型校验，不能自报身份。工具复用 AgentMemory，写操作沿用 SHA-256 冲突检查和审计。GET 不提供独立事件流，客户端无法经 MCP 管理项目、执行任意上游工具或获取原始文件系统。Host 默认限本机，远程使用 MEMORA_MCP_ORIGIN 配置明确的 HTTPS 来源。

## 验证

`python scripts/check.py` 包含临时 SQLite、同路径双 Agent、跨工作区、授权前拒绝、失败恢复和前端状态测试。设置 `MEMORA_TEST_POSTGRES_URL` 为一次性 PostgreSQL 的 SQLAlchemy asyncpg 地址，可在独立事务和临时 schema 中验证迁移及约束。设置 `MEMORA_TEST_RUNTIME_ROOT` 为包含 `basic-memory-runtime` 虚拟环境的临时目录，可检验真实双项目映射和 Agent 索引搜索。两项均不得指向用户数据目录或生产数据库。

### 阶段二编码规范复核记录

| 核查项 | 实现与验证证据 |
| --- | --- |
| 分层与接口 | 检索、写入与审计编排从 REST 路由移入 application/agent_memory.py。api/agent_mcp.py 只注册固定工具并转换输入输出。tests/test_architecture.py 检查导入边界 |
| 认证与隔离 | tests/test_app.py 的 StreamableMCPTests 启动真实 HTTP 服务和官方 SDK 客户端。覆盖同路径并发写、独立读取、检索、跨工作区和用户项目拒绝、禁用和轮换。拒绝路径额外监测根目录和上游入口是否被调用 |
| 迁移与生命周期 | tests/test_migrations.py 在 SQLite 和临时 PostgreSQL 上验证约束。PrivateAgentTests 验证重复创建、回滚、配置发布失败、禁用、归档与恢复，真实引擎验证使用 Basic Memory 1.1.0 和 SQLite |
| 文件一致性 | 新建使用同目录临时文件和硬链接发布，目标已存在时不覆盖。tests/test_concurrency.py 覆盖编码失败清理、重复创建和并发更新。存储卷须支持硬链接 |
| 前端与凭证 | 继续使用 api/client.ts。frontend/tests/agents.test.ts 覆盖重复提交、迟到响应、切换账号及模板。浏览器核对了实际端口和刷新后的入口 |
| 检查结果 | 根目录执行 python scripts/check.py --install 后再执行 python scripts/check.py。最终后端 52 项、前端 6 项均通过，无跳过。Ruff、ESLint、Prettier、类型检查和构建通过。反例主动触发 SDK 对未知工具及无效 Host、Origin 的警告 |

Codex CLI 在临时 CODEX_HOME 下识别了文档模板。VS Code 示例通过 JSON 解析。未在这两个客户端中执行端到端对话，未验证远程 TLS 反向代理、Windows 或 PostgreSQL 上的真实引擎索引。该记录只覆盖本次改动与上述环境。
