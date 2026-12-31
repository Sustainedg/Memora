# F-04 搜索、嵌入模型与向量索引

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
提供 local（离线路径/内容）、indexed（全文）、vector（语义）、hybrid（混合）检索；支持单项目与显式多项目联合检索；管理工作区/共享引擎的嵌入模型与向量索引任务，支持增量补齐、全量重建、失败恢复和明确的状态展示。

## 用户角色与前置条件
- 人类用户可搜索自己 Workspace 的活动项目；管理员可维护共享引擎设置与任务；Agent 按项目授权搜索。
- 索引检索要求项目已在 BM 登记且有唯一映射；语义/混合要求引擎运行、模型可用、向量就绪。未就绪时返回 409/503 并提示。
- 涉及模型切换/重建时需确认数据处理范围与费用（远程模型会把笔记内容发送给模型服务）。

## 正常流程
1. **检索入口**：
   - 单项目 Agent：`GET /api/agent/v1/projects/{project_id}/search?q=&mode=`，默认 `local`。
   - 跨项目联合：`POST /api/agent/v1/projects/search` / `POST /api/workspace/projects/search`，body `project_ids`（1–32 个不重复平台 ID）、`q`（1–256 字符非空白）、`mode`（`indexed`/`vector`/`hybrid`，默认 `indexed`）。
   - 网页默认当前项目 local；用户切到跨项目模式并选择范围。
2. **授权与映射**：一次授权查询校验全部目标项目（同 Workspace/共享授权/活动状态）；分别校验根目录与上游 external UUID、内部整数 ID 的双重映射，只向 BM 提交已核验编号；任一项目未授权/已归档/映射缺失整次请求拒绝。
3. **结果**：返回平台 `project_id`、`path`、`preview`（当前文件开头 240 字符）、`sha256`；保持引擎首批命中顺序，同项目同路径去重；响应 `Cache-Control: no-store`，不缓存授权或内容。
4. **嵌入模型设置**：`GET/PUT /api/setup/embedding`（isolated）或 `/api/admin/engine/setup/embedding`（shared）；`POST .../embedding/test` 用固定文本验证连接、维度、有限值与非零；`PUT /api/setup/settings`（或管理员路径）可同时提交模型与其他设置并要求原子生效。
5. **索引任务**：`POST /api/workspace/vector-job`（body 仅布尔 `full`：false 增量，true 全量）或管理员共享接口 `/api/admin/engine/vector-job`；登记任务返回 202 + 任务 ID，并发重复返回 409。后台依次执行 check → configure → registry → index → verify → restart。
6. **状态**：`GET /api/workspace/vector-job?project_id=`（或 `/api/admin/engine/vector-job`）只读最近任务、当前项目计数和运行状态，禁止缓存；轮询不扫描目录/不启动引擎/不调用模型。页面展示工作区引擎、待同步、向量就绪 x/y、已完成项目数与最近任务。

## 业务规则与状态转换
- 文件无变化也可能缺向量（例如维度变化触发上游重建存储）；重启成功、同步完成、进程运行、存储占用都不能证明语义检索已恢复。禁止通过修改 ready 标记修复。
- 模型验证：保存前先用固定文本预检；候选参数和密钥仅存在执行内存，任务快照不保存密钥；验证失败时本次提交的其他设置也不生效。已有 SQLite 引擎库和 PostgreSQL 工作区缺少确认返回 409；尚无引擎库的新 SQLite 工作区保留离线配置兼容性。
- 任务快照：工作区根 `vector-job.json`，原子替换、拒绝符号链接，只保留最近一次；首次落盘失败返回 503 且不改配置；终态写盘失败保留 storage 错误。配置与状态无跨文件原子事务；中断在 configure 阶段时要先核对实际生效设置。
- 任务恢复：浏览器断开不取消任务；平台关闭取消任务；异常退出遗留的 running 在下次读取时记为 `interrupted`，不擅自重放付费任务。增量/全量任务均先扫描文件再处理向量，全量强制重新计算；验证失败不回滚旧索引。
- 执行隔离：安装、预检、索引维护、平台升级/维护阻断从提交到结束互斥；不同工作区可并行预检与重建；重建期间暂停该 Workspace 的 HTTP 进程并持工作区锁，完成后逐项目核对分块计数再恢复引擎；失败尝试恢复引擎，恢复失败提示手动重启（`recovery_failed`）。
- 维度/模型：维度变化会影响同工作区共享向量存储；相同维度不同模型也可能空间不同，换模型后仍应重建；测试连接与实际批量调用分开。
- 平台复用上游分块、嵌入与 `_reindex` 内部实现及配置工厂；升级 BM 前必须重新验收这些内部接口、分块表和返回状态。单项目子进程超时 1 小时。
- 统计语义：ready 比例反映分块清单，不逐条验证物理向量，也不能证明最新文件已发现；未就绪数=总数-ready，不直接等于失败数；统计不可用显示“未知”而非 0；管理员汇总是全平台活动项目，不可作为当前项目独立校验。

## 权限与异常行为
- 搜索只查已授权项目集合；禁止先搜全 Workspace 再过滤；传入未授权/重复/超 32 个项目或空/超长查询按契约拒绝（400/422/404）。
- 单项目 local 只读该目录；索引模式只查该映射；跨项目结果必须同时匹配双编号，异常归属/重复结果返回 409/503，不返回部分结果。
- 未映射/未登记 409；引擎不可用、模型不可用、语义不可用 503；验证超时 504；维度不匹配 422；模型验证失败 502；并发任务 409；存储/写入失败 503。
- 管理员共享设置接口仅管理员可用（403/401）；共享重建期间所有用户索引搜索可能中断，页面应提示。

## 可验证验收标准
- 两项目同名路径、同内容笔记测试：授权范围外项目不被搜索返回；撤权后新请求拒绝。
- 中文近义查询（如“宠物看病”“西红柿怎么栽培”）能把对应项目排在首位（在指定模型/阈值环境验证）。
- 384→1024 维切换后旧向量清零；增量补齐恢复；错误维度被拒；未改文件也能发现缺向量。
- 任务并发提交 409；轮询不触发目录扫描/引擎启动/外网；断网/刷新/切换账号状态正确恢复或清空；平台重启 running 标 interrupted 不重放。
- 预检失败不提交候选配置；设置保存失败其他设置不变；配置文档流失败无半写状态。
- 索引未就绪/未知统计不显示 0；无映射时拒绝索引检索并提示同步。

## 相关实现与验证
- 架构：`../architecture.md` 第 5 节；[ADR-0005](../../decisions/0005-agent-search.md)、[ADR-0007](../../decisions/0007-vector-lifecycle.md)；运维：`../operations.md`、仓库 `../vector-index.md`。
- 代码：`application/search.py`、`application/indexing.py`、`application/embedding.py`、`infrastructure/index_jobs.py`、`infrastructure/notes/views.py`、`infrastructure/notes/adapter.py`、`api/workspace.py`、`api/settings.py`、`worker.py`。
- 测试：`tests/test_scoped_search.py`、`test_index_jobs.py`、`test_vector_engine.py`、`test_chinese_search.py`、`test_live_runtime.py`、`test_shared_engine.py`、`frontend/tests/vectorJob.test.ts`。
