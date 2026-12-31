# 功能规格索引

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

> 按完整业务能力划分，不按页面、文件或函数拆分。每个功能独立于具体实现；接口与表结构变化属于技术设计。规格来自 v0.0.3 的整理；最新实现与验证范围请查架构、ADR、代码和测试，不能以规格代替验收。

| 编号 | 功能 | 文档 |
| --- | --- | --- |
| F-01 | 账号、登录与工作区隔离 | [01-accounts-and-workspaces.md](01-accounts-and-workspaces.md) |
| F-02 | 项目生命周期、存储布局与目录迁移/重新关联 | [02-projects-and-storage.md](02-projects-and-storage.md) |
| F-03 | 笔记读写、版本历史与知识图谱 | [03-notes-history-and-graph.md](03-notes-history-and-graph.md) |
| F-04 | 搜索、嵌入模型与向量索引 | [04-search-and-vector-index.md](04-search-and-vector-index.md) |
| F-05 | Agent、凭证与受限 REST/MCP 接入 | [05-agents-and-credentials.md](05-agents-and-credentials.md) |
| F-06 | 共享项目与显式成员授权 | [06-shared-projects.md](06-shared-projects.md) |
| F-07 | 引擎安装、候选预检、受控切换与恢复 | [07-engine-lifecycle.md](07-engine-lifecycle.md) |
| F-08 | 平台自升级与回滚 | [08-platform-upgrade.md](08-platform-upgrade.md) |
| F-09 | 首次部署与初始化向导 | [09-first-run-initialization.md](09-first-run-initialization.md) |
| F-10 | 前端双空间、路由与任务恢复体验 | [10-frontend-experience.md](10-frontend-experience.md) |

通用约定：
- 授权在读取/写入/检索前执行；错误不泄露对象是否存在、绝对路径或密钥。
- 长任务先持久化再执行，返回 202 + 任务 ID；状态查询禁止缓存且不触发安装、引擎启动或外网请求。
- 规格模板：功能 ID/名称；目标与范围；用户角色与前置条件；正常流程；业务规则与状态转换；权限与异常行为；可验证验收标准；相关架构、接口和测试链接。
