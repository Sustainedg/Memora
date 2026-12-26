# ADR-0001：以 Project 作为记忆访问控制边界

- 已接受 Workspace 和 Project 的边界划分。阶段一已实现用户侧主要流程，验收缺口见[核查记录](../功能文档/phase-one-review.md)。阶段二每个可用 Agent 独占一个私有 Project。第 6 条的原提案已由 [ADR-0004](0004-shared-projects.md) 取代。
- 日期：2026-12-17。

## 背景

引入 Project 注册表之前，平台以 User 和 Workspace 隔离数据，笔记接口、图谱和摘要按一个固定目录工作。早期草案曾考虑在单个笔记集合中通过 scope 区分用户私有、Agent 私有和共享笔记。

上游 Basic Memory 已将 Project 定义为独立知识库，具有各自的笔记、图谱和搜索索引。Agent 需要一个私有知识库，并可选择与同一 Workspace 的其他 Agent 共享某个知识库。以 Note 为首要授权对象会重复实现上游 Project 边界，并要求平台在每一种检索和图谱操作中维护更细粒度的过滤。

## 决策

1. Workspace 是平台租户边界，当前由一个 User 拥有。
2. Basic Memory Project 是首要记忆授权边界；Project 中的 Note 默认继承 Project 权限。
3. User 可以管理其 Workspace 的所有 Project。
4. Agent 使用独立凭证，只能访问数据库授权给它的 Project。
5. Agent 私有内容放入 agent_private Project；多个 Agent 共享内容放入 workspace_shared Project。
6. workspace_shared 对同 Workspace 的活动 Agent 默认开放读取；can_write 由用户按 Project、按 Agent 授权；删除还需单独的 can_delete。
7. 旧笔记迁移为 user_private Project，不默认向 Agent 开放。
8. 平台 Project 注册表是所有权与访问控制的权威来源；Basic Memory 配置和项目 ID 是运行时适配所需的映射。
9. Basic Memory 的单 Project MCP 锁只作为纵深防护，不替代平台的 Agent 认证、Project 授权或 API 代理过滤。
10. 匿名公开分享、跨 Workspace 分享、Workspace 多用户成员和同一 Project 内逐 Note ACL 不在前三阶段范围内。

## 后果

### 好处

- 授权范围与 Basic Memory 原生知识库边界一致。
- 每个 Agent 私有 Project、多个 Agent 共享 Project 都能使用同一模型。
- 搜索、图谱和向量查询可在 Project ID 层执行过滤，不需要在全量结果中逐 Note 藏内容。
- 私有项目和共享项目都可以继续使用每个 Workspace 独立的 Basic Memory 运行时与数据库。

### 成本和约束

- 平台需要增加 Project 生命周期、平台 ID 与 Basic Memory ID 映射，以及配置对账和失败恢复。
- 每个笔记、搜索、图谱、导出和代理入口都必须显式绑定已授权的 Project。
- 共享写入和删除需要逐 Agent 授权、即时撤销、缓存失效和审计事件。
- Basic Memory API 与本地文件路径本身不能替平台执行 Agent ACL；Agent 不得直连无过滤的上游服务或挂载 Workspace 文件。

## 考虑过的方案

### 先实现 Note 级 ACL

暂不采用。它适用于同一个 Project 中存在不同访问范围的笔记，但当前需求是按知识库隔离 Agent；先做 Note ACL 会增加搜索、图谱、缓存和索引过滤的复杂度。

### 每个 Agent 复制一套 Basic Memory 数据库

暂不采用。私有和共享 Project 都可以由一个 Workspace 级运行时承载；复制数据会增加索引、同步和共享写入冲突。

### 只使用 Basic Memory 的单 Project MCP 锁

不单独采用。该锁可限定一个 MCP 进程的项目范围，但不能为平台 Agent 凭证提供身份认证，也不能保护平台未过滤的 REST 代理。

## 人类用户认证的兼容性

不同 FastAPI 版本对缺少 Bearer 凭证的默认响应有差异。平台自行决定认证失败的 401 响应，避免前端将登录失效误判为权限不足。管理员检查在身份确认后执行，保留 403。项目不可见时仍遵循项目边界的错误约定。

## 参考

- [Basic Memory：Projects and folders](https://docs.basicmemory.com/concepts/projects-and-folders)
- [Basic Memory：Local MCP tools](https://docs.basicmemory.com/local/mcp-tools-local)
- [Basic Memory：Configuration](https://docs.basicmemory.com/reference/configuration)
