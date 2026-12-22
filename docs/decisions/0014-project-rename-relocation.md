# ADR-0014 项目改名与目录迁移任务

- 状态：已实现，已验证 Windows、SQLite、BM 1.1.0 的 isolated 与 shared 在线迁移
- 日期：2026-12-22
- 关联：`docs/architecture.md`、`docs/storage-bm-execution-plan.md`、ADR-0010、ADR-0013

## 背景

项目显示名与同步根下的目录名需要能够分开修改。目录改名会影响单库同步路径、Basic Memory 项目登记和正在进行的读写；进程中断、外部同步写入或目标目录被占用时，不能让未知状态被覆盖或自动接管。项目权限与显示名使用不同的版本语义，显示名变更不应改变授权缓存版本。

## 决策

- 项目新增独立 `revision`，与 `permission_version` 分离；显示名和目录迁移成功后递增 `revision`。请求携带 `request_id`、`expected_version` 与显式 `move_directory`，重复请求按 `(workspace_id, request_id)` 返回原结果，旧版本或目标占用返回 409。
- 改名与目录迁移仅由 Workspace 所有者操作，路由沿用项目前缀 `PATCH /api/workspace/projects/{project_id}/name`。默认只改显示名，不动目录、ID、文件内容、权限、历史和默认关系；Agent 私有项目同步更新所属 Agent 名称，不绕过 Agent 生命周期改变归属。
- 目录迁移使用持久化 `ProjectRenameTask`，记录源名、目标名、源/目标/临时目录、阶段（prepared、directory_moved、committed、completed、rolled_back、blocked）、期望/实际修订号、目录清单和结果快照。迁移前冻结项目门并等待项目读写排空，通过 `index_maintenance` 停止相关引擎监听。shared 模式先取得实例协调锁，再进入工作区锁与项目门。
- 同卷排他改名，禁止覆盖或接管已有目录；仅大小写变化使用任务独占的临时中间名。改名后校验源/目标目录清单一致，再在单个事务中更新项目名称、目录、根路径、清空待重新登记的映射、递增修订号并写入审计事件；提交后发布登记、按原运行状态同步/恢复引擎，最后标记 completed。
- 未提交的任务只复原源目录，已提交的任务只重试登记。目录清单包含根目录的设备号和文件标识、相对路径、大小与摘要。数据库事务写入后、提交前和恢复访问前复验源、目标与临时位置。只有原目录独占预期位置且清单一致，才允许继续。原子改名能力不足时也必须证明原目录完好才能标记 `rolled_back`。其余不确定情况转为 `blocked`，保留现场。缺少目录身份的旧版未决清单无法自动证明归属，升级前宜先处理未决任务。
- 所有项目读取入口通过项目门等待排空，并在门内重新读取项目与根路径。普通发布排除未决项目，人类与 Agent 的项目入口仅在 `completed` 或 `rolled_back` 后恢复。只有正在登记的迁移可在复验后临时发布自己的目标，授权范围覆盖引擎启动前的配置发布。
- 数据库迁移 `0010_rename_binding` 增加可空字段 `source_memory_project_id`。移动前核对原路径与 BM UUID 的唯一映射。BM 1.1.0 配置同步不能更新已有路径，因此先按原 UUID 调用 `PATCH /v2/projects/{external_id}` 更新服务端推导的路径，再同步配置并核验同一 UUID。若原引擎已停机且已有登记，短暂启动它并在登记后恢复停机。
- 上游超时保留 `committed`。重复请求、重启恢复、后台和手动同步先确认原 UUID 仍指向源或目标。若路径已更新，跳过重复 PATCH。配置同步会删除配置中缺失的登记，因此同一引擎在已有绑定等待恢复时暂缓其他目录迁移和普通同步。shared 下其他工作区不得代为恢复。已隔离的 `blocked` 项目不阻止其他项目独立登记。
- 目录迁移始终持有 `index_maintenance` 维护互斥（即使原引擎离线），提交前复验源目录仍缺失、目标清单未变；`committed` 任务在重复请求/重启重试前重新核验清单，外部写入转 blocked。POSIX 使用 `renameat2(RENAME_NOREPLACE)` 原子排他改名，平台不支持时安全拒绝并区分“能力不足”；Windows 依赖 rename 不覆盖语义，禁止覆盖已有目录。目录清单扫描遇到任何异常即失败，禁止用不完整清单恢复。
- 平台数据库迁移 `0009_project_relocation` 增加 `project.revision` 与 `project_rename_task` 表；前端在项目管理页展示当前名称与完成后名称，提供目录迁移影响提示、提交禁用、错误重试复用 `request_id` 以及账号切换后的迟到响应丢弃。

## 后果

- `tests/test_relocation_live.py` 使用临时数据和真实 BM 进程，检查进程重启、原项目 UUID、文件摘要、重复提交、读取与索引检索。真实浏览器刷新、NAS 同步工具、Linux/Docker 与 PostgreSQL 组合仍待验证。
- 恢复入口是 `ProjectService.recover()`；blocked 任务保留目录和任务记录，需人工核实后处理，不自动覆盖或删除文件。
