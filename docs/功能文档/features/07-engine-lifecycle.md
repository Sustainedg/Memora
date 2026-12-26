# F-07 引擎安装、候选预检、受控切换与恢复

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
在单实例平台内安全安装和升级上游 Basic Memory 引擎：候选版本独立安装、隔离兼容预检、受控切换、可验证恢复点、自动回滚与维护阻断；管理员的引擎管理页展示候选版本、兼容记录、任务阶段和恢复指引。

## 角色与前置条件
- 仅平台管理员可提交/查询安装、升级、切换、维护任务和兼容记录；普通用户/未登录返回 403/401。
- 平台数据库已迁移；部署数据目录可写；网络可访问 PyPI（或预先准备安装包/模型缓存）。
- 切换前已备份；有迁移风险的切换必须能生成并核验恢复点。

## 正常流程
1. **查看**：`GET /api/installation`（PyPI 列表 + 本地状态）、`/api/installation/local`（本地 dist-info）、`/api/installation/job`、`/api/admin/engine/status`、`/api/admin/engine/compatibility`。响应禁缓存；轮询不启动引擎/不访问外网/不触发安装。PyPI 列表不等于已验证列表；单版本或未实测组合标注「跨版本未验证」/「未验证」。
2. **提交**：`POST /api/installation/install` 或 `/upgrade`，可选 `version`（`x.y.z`）和 `Idempotency-Key`（或 `idempotency_key`/`request_id`）；返回 202 + 任务对象。同幂等键重复提交返回原任务；安装、预检、索引维护、平台升级或维护阻断占用资源返回 409。
3. **候选安装**：在 `basic-memory-environments/<UUID>/` 用最终路径创建独立 venv，不移动已创建 venv、不改动活动环境。部署级指针 `engine-runtime.json` 是引擎解释器唯一来源；未设置时使用兼容环境 `basic-memory-runtime`；指针非法、指向缺失环境或版本不一致时拒绝启动引擎，**不回退旧环境**。
4. **隔离预检**：与候选安装共用部署级互斥，互斥覆盖整个预检；期间拒绝新引擎启动/重启/索引维护/平台升级，已运行引擎读写与本地笔记读写不受影响。临时沙箱合成两个用户、五个项目（中文名、空格名、Agent 前缀目录）；跨版本由旧版本真实创建临时 SQLite 或 PostgreSQL 库及副本，重写并核验所有绝对路径、配置、连接和回环端口；候选进程不得写回原目录/库或继承个人密钥。能力结果区分 `passed` / `failed` / `not_applicable` / `unverified`；任一项 failed/unverified 不记录为已验证。预检未通过（含返回 `verified=false`）删除候选环境，仅验证通过的候选保留。
5. **兼容记录**：写入部署级 `engine-compatibility.json`，按平台版本、BM 来源/目标版本、模式、数据库、OS、功能配置区分，不含绝对路径；损坏记录报告 `invalid` 而非猜测。
6. **受控切换**：阶段持久化为「候选安装 → 能力验证 → 备份核验（生成并核验恢复点）→ 停旧进程 → 切换 → 业务复验 → 完成 / 自动恢复 / 维护阻断」。切换只激活本次预检通过的确切 `CandidateEnvironment.environment_id`，并原子替换 `engine-runtime.json`。
7. **恢复点**：必须包含旧指针/旧环境标识、引擎配置、SQLite 数据库快照、项目目录文件和平台项目映射；缺少或无法验证恢复点（含 PostgreSQL 暂不支持本地可验证数据库快照）禁止有迁移风险的切换。
8. **维护窗口**：只有进入短切换窗口才以维护状态阻止与恢复点快照不一致的写入（人类笔记写、代理写、Agent 写删、项目生命周期写入，注册/配置/嵌入/Agent 创建等写接口返回 409）；切换前保持既有读写。
9. **失败恢复**：业务复验失败停止新引擎，按恢复点同时恢复旧指针/解释器、配置、SQLite 数据库、被改写文件和平台项目映射，并验证旧版可用；恢复不完整则保持维护阻断并输出不含绝对路径或密钥的恢复指引。
10. **重启中断**：平台重启将未完成 `running` 任务标中断阶段，不自动重放安装、切换或迁移；切换前中断原引擎保持有效；已切换指针的任务仅按已核验恢复点安全恢复，缺失恢复点则保持维护阻断。

## 业务规则与状态转换
- 单实例部署依赖进程内/部署级互斥；多副本前需跨进程互斥、任务归属与恢复。
- 所有任务状态原子写 `installation.json`；事件最近 12 条与结果不含原始 pip 输出、绝对路径或密钥。
- 引擎环境独立于平台发布目录；平台不改写 BM 内部数据库表，只通过配置发布接口、官方 CLI/内部 `_reindex` 入口操作（升级 BM 必须重新验收这些内部接口）。
- 共享实例与个人实例均受同一套候选预检/切换规则；共享实例不继承个人密钥；候选进程环境变量显式白名单。
- `engine-runtime.json` 指针优先级高于兼容环境；指针损坏必须报错并告警，不可静默降级。

## 权限与异常行为
- 非管理员 403、未登录 401、资源占用/预检/维护阻断 409、状态保存失败 503、预检任务自身失败按阶段记录并在任务结果中返回可操作错误码。
- 预检失败清理候选环境；恢复点缺失拒绝切换且原引擎不变；恢复不完整保持维护阻断；恢复指引不含敏感路径/密钥。
- 前端/接口：引擎管理页展示运行版本、活动环境与指针损坏告警、候选版本、兼容预检记录（能力状态与原因）、任务阶段、失败阶段、回滚/维护阻断状态与恢复指引；加载/空列表/维护/轮询错误时禁用提交；断网只重连不改任务状态；切换账号或卸载后清空并丢弃迟到响应。

## 可验证验收标准
- 幂等键重复提交返回原任务；并发提交/索引维护/平台升级占用时 409；状态查询不触发安装/引擎/外网。
- 指针未设置用兼容环境；指针非法/缺失环境/版本不一致拒绝启动，不回退。
- 预检在临时沙箱运行且不写回原目录/库、不继承个人密钥；能力状态四态正确归类；failed/unverified 不放行且候选清理。
- 真实 Basic Memory 1.0.0 → 1.1.0 在 SQLite × macOS 的 isolated/shared 成功切换与失败回滚演练（旧/新均真实进程与 SQLite，故障注入业务复验失败与文件/配置/映射改写）。
- 切换前中断原引擎有效；切换后中断仅按核验恢复点恢复；恢复点缺失保持维护阻断；数据库/迁移失败不自动重放。
- PostgreSQL 有迁移风险切换因无本地可验证快照被拒。
- 真实 BM 1.1.0 在线重新关联、blocked 隔离验收通过（见 ADR-0014 记录）；真实浏览器/多实例等未验证项明确列出。

## 相关实现与验证
- 架构：`../architecture.md` 第 4、6 节；[ADR-0002](../../decisions/0002-installation-jobs.md)、[ADR-0008](../../decisions/0008-shared-engine.md)、[ADR-0010](../../decisions/0010-maintenance.md)、[ADR-0013](../../decisions/0013-fresh-storage-layout.md)；运维：`../operations.md` 第 5 节。
- 代码：`application/installations.py`、`application/engine_preflight.py`、`application/engine_switch.py`、`application/engine_recovery.py`、`infrastructure/runtime/*`、`api/admin.py`、`manager.py`。
- 测试：`tests/test_installations.py`、`test_engine_preflight.py`、`test_engine_switch.py`、`test_live_engine_upgrade.py`、`test_config_publication.py`、`frontend/tests/engine.test.ts`、`installation.test.ts`。
