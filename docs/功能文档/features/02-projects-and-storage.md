# F-02 项目生命周期、存储布局与目录迁移/重新关联

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
在 Workspace 内管理多个独立知识库 Project：创建（私有/共享）、设为默认、归档/恢复、删除、只读存储视图；支持显示名修改、目录迁移与外部改名后的受控重新关联。每个 Project 对应同步根下一个直接子目录。

## 用户角色与前置条件
- 仅 Workspace 用户（所有者）可管理本项目生命周期、目录和授权；Agent 不可创建/删除/改可见范围/改配置。
- 新用户注册时自动创建初始默认项目 `个人知识库`（`user_private`），目录为 `users/<User.id>/project/个人知识库/`。
- 依赖数据库迁移到当前版本；项目目录位于用户同步根下。

## 正常流程
1. **创建**：`POST /api/workspace/projects`（`name`、可选 `shared`、可选 `request_id`）→ 校验名称/冲突/目录占用 → 创建目录与 Project 记录 → 发布本地引擎配置并登记 BM 映射。`shared=true` 创建 `workspace_shared` 项目，初始无成员。
2. **列表**：`GET /api/workspace/projects` 返回活动项目；`GET /archived` 返回归档项目。显式 `project_id` 请求不可回落到默认项目。
3. **默认切换/归档/恢复**：`PUT /{project_id}/default`、`DELETE /{project_id}`（归档）、`POST /{project_id}/restore`；兼容旧接口可使用默认项目。
4. **改名**：`PATCH /{project_id}/name`，请求含 `name`、`move_directory`、`expected_version`、`request_id`。默认只改显示名；勾选同时迁移目录才移动文件夹。
5. **重新关联**：`GET /{project_id}/reassociation-candidates` 列出本人工作区下未被占用且与归属证据完全一致的直接子目录（返回短期 `candidate_id`、目录名、过期时间，不含路径）；`POST /{project_id}/reassociate` 只接受 `candidate_id`、`expected_version`、`request_id`。
6. **同步与存储视图**：`POST /sync` 重试待同步；`GET /api/workspace/storage` 返回同步根相对路径、各项目目录状态与登记状态。

## 业务规则与状态转换
- **名称规则**：显示名 1–64 字符，仅字母/数字/空格/点/下划线/连字符；拒绝空值、控制字符、路径分隔符、绝对路径/盘符、尾随点/空格、Windows 保留设备名（含 COM/LPT 变体）；Unicode NFC 归一化；目录字节长度 ≤255；`directory_key` 大小写折叠+NFC 防重名。不做静默截断、UUID 后缀、覆盖或合并。
- **项目状态**：`active`、`provisioning`、`deleting`、`deleted`；非 active 项目不可读，Agent 统一 404。归档保留文件、名称、ID；恢复必须使用原项目和原目录；原目录缺失时恢复返回 409，不自动创建空目录。
- **删除**：默认项目不可直接删除，需先切换默认；删除先标 `deleting` 并立即拒绝新 Agent 请求；默认保留 Markdown 文件，永久删除需明确选择并二次确认。
- **默认项目**：同一 Workspace 至多一个活动的默认项目（数据库部分唯一索引）；创建幂等键 `(workspace_id, request_id)` 保证重试不重复建项目。
- **配置发布与映射**：Project 注册表是所有权/授权权威来源；配置发布后按目录核对唯一 BM external ID，成功事务保存 `memory_project_id` 并清除 `Workspace.sync_pending`。普通读取不对账整个 Workspace；启动恢复/后台重试/手动同步保护未完成登记原 UUID。失败不丢状态，重试不重复建库。
- **目录迁移任务**：`ProjectRenameTask` 阶段 `prepared → directory_moved → committed → completed`，异常进入 `rolled_back` 或 `blocked`。迁移前冻结项目门并等待读写排空；同卷排他改名（POSIX `renameat2(RENAME_NOREPLACE)`，不支持时安全拒绝；Windows 依赖不覆盖语义）；仅大小写变化使用任务独占临时名；改名后校验目录清单一致，再单事务更新名称/目录/根路径、清空旧映射、递增 `revision`、写审计；提交后发布/登记并恢复引擎。缺少目录身份或证据不一致转 `blocked`，保留现场，不覆盖、不自动恢复。
- **未决任务隔离**：迁移未完成/blocked 时，人类与 Agent 访问被拒（409/隔离），普通发布排除该项目，但不得阻塞同引擎其他健康项目登记与检索。
- **归属证据**：`project_ownership_evidence` 只在可信检查点刷新（创建/初始化、人类笔记创建/更新、Agent 创建/更新/删除）；读取/搜索/导出不刷新。目录根设备号/文件标识不一致视为被替换，标记隔离，刷新证据和发布配置均拒绝，直至明确恢复/重新关联。
- **重新关联**：不自动创建、不扫描认领、不按相似名称匹配；必须用户明确选择候选且目录清单与证据完全一致、源目录仍缺失、候选未过期未消费、无占用；成功消费候选并创建 `reassociate` 持久化任务（不移动文件），沿用迁移恢复流程。未知内容不挂到已有 Agent 授权下。
- **存储视图状态**：`ready`、`missing`（暂停同步，不要新建空目录）、`conflict`（目录异常禁止访问）、待同步；归档显示已归档；只输出相对路径，绝不输出绝对路径或启动引擎。

## 权限与异常行为
- 名称冲突/目标占用/版本过期/迁移未决/目录隔离/目录缺失/文件系统不支持原子改名/配置同步不可用等分别返回 409；路径越界按 500/422 等既有契约，错误不含绝对路径。
- Agent 对不可见或未决项目统一 404 或 409 迁移阻断；不能通过项目路径、memory:// 或 ID 绕过。
- 外部改名/同步写入/目标被占用时，平台不覆盖未知内容；`blocked` 需人工核实后通过 `ProjectService.recover()` 处理。

## 可验证验收标准
- 创建同名/同目录键项目被拒；重试同 request_id 返回原项目，不产生重复目录或记录。
- 归档后项目不可读写、撤销登记；恢复后正文与 ID 不变；原目录缺失恢复失败且不创建空目录。
- 改名只改显示名时目录/ID/内容/权限/历史不变；移动目录后旧目录消失、目标清单一致、BM 原 UUID 保留、重启与重复提交可恢复。
- 中断在提交前只复原源目录，提交后只重试登记；外部写入使任务转 `blocked`，其他项目仍可登记检索。
- 同一路径两项目不能共享目录；符号链接/联接点/路径穿越/被替换根目录访问被拒（409/503）。
- 仅本人 Workspace 项目可见；跨用户/跨 Agent 访问被拒；未决项目所有入口拒绝。
- 重新关联只接受有效候选 ID；过期/占用的候选被拒；拒绝原始路径字段。
- `GET /api/workspace/storage` 不含绝对路径，不触发引擎启动。

## 相关实现与验证
- 架构：`../architecture.md` 第 3、5、6 节；`../data-model.md`；[ADR-0013](../../decisions/0013-fresh-storage-layout.md)、[ADR-0014](../../decisions/0014-project-rename-relocation.md)。
- 代码：`api/projects.py`、`application/projects.py`、`domain/projects.py`、`infrastructure/project_storage.py`、`infrastructure/runtime/registry.py`；迁移 `0003`、`0004`、`0008`–`0011`。
- 测试：`tests/test_project_relocation.py`、`test_storage_layout.py`、`test_concurrency.py`、`test_config_publication.py`、`test_relocation_live.py`、`test_storage_layout.py`、`test_fresh_storage.py`。
