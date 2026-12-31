# F-03 笔记读写、版本历史与知识图谱

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
在授权 Project 的根目录内读写 Markdown 笔记：创建、读取、更新、历史查看、列表预览、知识图谱；供网页工作台与 Agent 共同使用，但双方授权路径独立。

## 用户角色与前置条件
- 人类用户：本人 Workspace 内的活动 Project；通过 JWT 认证。
- Agent：仅被授权且活动状态的项目；通过独立 Bearer（REST/MCP）。
- 项目目录必须存在且通过路径/身份校验；未决迁移项目拒绝访问。

## 正常流程
1. 读：`GET /api/workspace/projects/{project_id}/notes/{path}`（兼容 `GET /api/workspace/notes/{path}` 使用默认项目）返回 `path`、`content`、`sha256`。
2. 创建：`POST /api/workspace/projects/{project_id}/notes?path=...`，body `content`（≤2,000,000 字符）；重名返回 409，不覆盖。
3. 更新：`PUT /api/workspace/projects/{project_id}/notes/{path}`，body `content` + 可选 `expected_sha256`；人类编辑器提交预期版本；冲突 409。
4. 历史：`GET /api/workspace/projects/{project_id}/history?path=...` 列出旧版本；带 `revision` 返回指定旧正文；旧版本需先载入编辑器并确认保存才覆盖当前正文。
5. 列表/预览：`GET /api/workspace/projects/{project_id}/notes`（摘要/列表接口由 workspace/overview 等提供）返回相对路径、修改时间与预览；摘要最多取最近若干项。
6. 图谱：`GET /api/workspace/projects/{project_id}/graph`；工作区级 `GET /api/workspace/graph`（或 `/workspace/projects/{project_id}/graph` 路由按代码）；解析 `[[链接]]` 形成节点与边，前端显示当前笔记一跳邻居和全图。
7. Agent 侧：`GET/POST/PUT/DELETE /api/agent/v1/projects/{project_id}/notes...` 与 MCP 工具；更新/删除强制 `expected_sha256`，删除是破坏性动作需确认。

## 业务规则与状态转换
- 文件是正文来源；所有写入落盘后再由引擎扫描/监听进入索引。索引更新有延迟，离线写入需等引擎处理。
- 路径合法性：只允许项目根目录内相对 Markdown 路径；拒绝绝对路径、`..`、空段、符号链接/联接点逃逸；路径长度受限。读取/创建/更新/删除均校验。
- 原子写入：创建使用同目录临时文件 + 硬链接/原子发布，已存在不覆盖；更新使用同目录临时文件原子替换；卷需支持硬链接；临时文件异常清理。
- 并发控制：更新/删除按 `expected_sha256` 乐观并发；冲突 409，不静默覆盖；文件系统适配器只协调本平台进程内锁，不覆盖外部进程并发写。
- 版本历史：更新前保存当前正文到 `history/{project_id}/{路径摘要}/...`，最多保留 30 份；归档/删除不删除历史。
- 图谱链接语法：`[[目标]]`、可带 `#标题` 与 `|别名`；解析只针对同项目，跨项目链接不自动解析。
- 归属证据刷新：人类笔记创建/更新与 Agent 创建/更新/删除成功后刷新 `project_ownership_evidence`；读取/搜索/导出不刷新。
- 编辑状态：前端进入设置中心或有未保存编辑时需提示；切换项目/账号清空旧视图与迟到响应。

## 权限与异常行为
- 所有读取入口复用同一 Project 授权策略；Agent 不能通过 note ID、路径、`memory://`、搜索或图谱访问未授权 Project。
- 未授权/不存在（Agent）统一 404；文件不存在 404；非法路径 422；已存在/冲突 409；项目目录隔离/缺失/迁移未决 409/503。
- 共享项目 Agent 需 `read` 可读/搜索/图谱/导出/附件，`write` 可创建/编辑/移动，`delete` 才可删除；无权限操作被拒；当前未开放 Agent 移动笔记。
- 大内容限制：请求体/正文上限、MCP 请求体 4 MiB；超限按 413/422 返回。
- 写入在引擎切换维护状态期间对人类/代理/Agent 返回 409。

## 可验证验收标准
- 同路径不同 Project 的笔记内容互不串读；切换默认项目不影响显式 ID 读取。
- 两 Agent 同路径笔记互相隔离（读/搜索/图谱）；跨 Workspace Agent 即使猜中 ID 被拒。
- 并发更新：旧 `expected_sha256` 返回 409；创建重名不覆盖；删除带错哈希被拒。
- 路径逃逸：`..`、绝对路径、符号链接/联接点逃逸被拒（Windows 权限不足的环境需补测）。
- 更新后历史可列出并可读取旧版本；最多保留 30 份。
- 双链解析正确生成节点与边，删除/改名后的图谱与列表按当前文件更新。
- 读取/搜索/导出不刷新归属证据；笔记写入后刷新。

## 相关实现与验证
- 相关：`../security.md` 第 4 节、`../data-model.md` 第 4 节、`06-shared-projects.md`。
- 代码：`api/notes.py`、`api/agent_memory.py`、`application/agent_memory.py`、`infrastructure/notes/filesystem.py`、`infrastructure/notes/adapter.py`、`infrastructure/notes/views.py`。
- 测试：`tests/test_app.py`、`tests/test_concurrency.py`、`tests/test_graph.py`、`tests/test_scoped_search.py`、`tests/test_frontend.py`。
