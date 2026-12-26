# DATA_MODEL.md — 数据所有权、实体关系与业务约束

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](architecture.md)核对。知识引擎接口化由 [ADR-0015](../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

> 以仓库 `v0.0.3` 的 SQLAlchemy 模型与 Alembic 迁移为准。平台数据库与引擎数据库分离；不要把两者混为一谈。

## 1. 数据所有权

| 数据 | 权威来源 | 说明 |
| --- | --- | --- |
| 平台元数据（账号、工作区、项目注册表、Agent、凭证、授权、审计、迁移任务、归属证据） | 平台数据库（SQLite 默认 `platform.db`，或 `MEMORA_DATABASE_URL` 指定的 PostgreSQL） | Alembic 版本化迁移；生产启动/请求不隐式改 schema |
| 笔记正文、附件、项目目录 | 文件系统（用户同步根 `users/<User.id>/project/<目录>`） | 文件是正文来源；索引可从文件重建 |
| 知识图谱、全文索引、分块与向量 | Basic Memory 自己的引擎库（isolated 为每个 Workspace 的 `memory.db`；shared 为 `shared-engine` 库） | 平台只读统计或经 BM 接口/官方 CLI 操作，不直接改写 BM 内部表 |
| 部署配置与任务状态 | 数据目录私有文件（`deployment.json`、`installation.json`、`update.json`、`vector-job.json`、`engine-runtime.json` 等） | 权限受限；不含明文模型密钥（任务快照不保存密钥） |
| 凭据/密钥 | 平台签名密钥（部署配置）、Agent 凭证摘要（平台库）、模型服务密钥（BM 配置目录） | 读取接口只返回 configured 状态，不回显明文 |

## 2. 平台实体与关键字段

### User / Workspace
- `User`：`id` UUID PK、`email` 唯一、`password_hash`、`is_admin`、`created_at`。首个注册账号自动为管理员。
- `Workspace`：`id` UUID PK、`owner_id` 唯一外键 → User、`data_dir` 唯一、`sync_pending` 布尔（默认 true）。当前一个 User 拥有一个 Workspace；`WorkspaceMember` 尚未实现。

### Project
字段：`id`、`workspace_id`、`name`、`memory_project_name`、`root_path`（唯一）、`directory_name`、`directory_key`、`memory_project_id`（可空，BM 外部 UUID）、`is_default`、`visibility`、`state`、`created_at`、`revision`、`permission_version`、`owner_agent_id`、`request_id`。

约束：
- `state IN ('active','provisioning','deleting','deleted')`。
- `visibility IN ('user_private','workspace_shared')` 时 `owner_agent_id IS NULL`；`visibility='agent_private'` 时必须非空。
- `owner_agent_id` 全局唯一 + `(workspace_id, owner_agent_id)` 复合外键指向 Agent，保证同 Workspace 绑定且一个 Agent 至多一个私有项目。
- `(workspace_id, id)` 唯一供复合外键引用；`(workspace_id, request_id)` 唯一用于创建幂等。
- `(workspace_id, name)`、`(workspace_id, memory_project_name)`、`(workspace_id, memory_project_id)` 唯一；`(workspace_id, directory_key)` 唯一防止大小写/Unicode 归一化后重名。
- 部分唯一索引：每个 Workspace 至多一个 `is_default AND state='active'` 的项目。
- `revision` 独立于 `permission_version`：显示名/目录迁移递增 revision；权限变更递增 permission_version。

业务规则：
- 一个 Project 对应同步根下一个直接子目录，不允许两个项目共用目录；`root_path` 由已验证用户目录 + 固定 `project` 段 + `directory_name` 推导，并校验 `directory_key`。
- 初始项目显示名与目录名均为 `个人知识库`；Agent 私有项目名为 `Agent · <名称>`。
- 归档保留文件和名称、撤销引擎登记、撤销所有共享授权；恢复必须用原项目与原目录，缺失目录不自动创建/模糊匹配/自动认领。
- 默认项目不能直接删除；需先切换默认项目或归档；删除先将 Project 标为 `deleting` 并立即拒绝新的 Agent 请求，默认保留 Markdown 文件，永久删除需用户明确选择并二次确认。

### Agent / AgentCredential
- `Agent`：`id`、`workspace_id`、`name`、`request_id`、`status`（`active`/`disabled`）、`disabled_at`、`created_at`；`(workspace_id, id)` 与 `(workspace_id, request_id)` 唯一。
- `AgentCredential`：`id`、`agent_id`、`key_prefix`（唯一）、`secret_hash`（256 位随机秘密的 SHA-256 摘要）、`expires_at`、`revoked_at`、`last_used_at`、`created_at`。明文只在签发响应显示一次。
- 一个 Agent 可同时持有多条凭证以支持平滑轮换；禁用撤销全部凭证；重新启用需重新签发。没有 Agent 硬删除入口。

### ProjectAgentGrant
复合主键 `(project_id, agent_id)`，另含 `workspace_id`、`access`（`read` / `write` / `delete`，`none` 表示撤销而非存储值）、`granted_by_user_id`、`created_at`、`revoked_at`。
- 复合外键保证 Project 与 Agent 属于同一 Workspace；服务层仍按 `ActorContext.workspace_id` 过滤。
- `delete` 只能与 `write` 同时授予；撤销 `write` 同时撤销 `delete`；撤销保留历史记录，不物理删除。
- 成员变更携带版本（`Project.permission_version`），旧版本返回 409；撤销提交后新请求立即失败，已获锁并在执行的写可完成。

### AuditEvent
`id`、`workspace_id`、`actor_id`、`actor_type`、`target_agent_id`（可空）、`project_id`、`action`、`result`、`created_at`。记录授权、共享、写入、删除等敏感操作的操作者与结果；**不记录笔记正文、密码或密钥**。文件系统与审计表无法跨系统原子提交，笔记变更在文件操作后记录成功/失败。

### AccountProfile
`user_id` PK/外键 → User（级联删除）、`display_name`（≤64）、`bio`（≤280）、`avatar_rgba`（固定 49152 字符的 96×96 RGBA Base64）、`version`。首次保存 version 0 → 1；后续按账号与版本条件更新，冲突 409。邮箱与角色不可经资料接口修改。

### ProjectRenameTask
字段：`id`、`workspace_id`、`project_id`、`request_id`（`(workspace_id, request_id)` 唯一）、`operation`（`rename`/`reassociate`）、`candidate_id`、`source_name`、`target_name`、`source_directory`、`source_memory_project_id`、`target_directory`、`temporary_directory`、`move_directory`、`expected_revision`、`applied_revision`、`stage`、`manifest`、`result`、`created_at`、`updated_at`。
- `stage IN ('prepared','directory_moved','committed','completed','rolled_back','blocked')`。
- 迁移前冻结项目门并等待读写排空；同卷排他改名；提交前复验源/目标/临时位置与清单；不确定即 `blocked` 保留现场；未决项目禁止人类与 Agent 访问且普通发布排除。

### ProjectOwnershipEvidence / ProjectReassociationCandidate
- 归属证据按 `(workspace_id, project_id)` 一对一并含 `directory_name`、`manifest`（根目录设备号/文件标识、相对路径、大小、SHA-256）、`quarantined_at`/`quarantine_reason`、`pending_checkpoint_at`、`updated_at`。只在可信检查点写入：项目创建/初始化、人类笔记创建/更新、Agent 笔记创建/更新/删除；读取/搜索/导出不刷新证据。
- 目录替换时证据标记 `directory_replaced` 并隔离；直到明确恢复/重新关联才解除。刷新证据遇引擎在线已绑定时，必须先等到可验证的索引完成检查点。
- 候选记录：`id`、`workspace_id`、`project_id`、`directory_name`、`directory_key`、`manifest`、`created_at`、`expires_at`、`consumed_at`；默认 5 分钟有效、一次使用后消费；只返回短期 `candidate_id`，不返回物理路径。

## 3. 迁移链（Alembic）

| 迁移 | 内容 |
| --- | --- |
| `0001_baseline` | User、Workspace 等基线表与索引 |
| `0002_admin` | 增加 `user_account.is_admin` |
| `0003_projects` | Project 注册表与初始项目登记 |
| `0004_registry` | 同步标记、创建请求唯一键与项目约束 |
| `0005_agents` | Agent、AgentCredential、审计等 |
| `0006_sharing` | 共享授权表与审计目标 Agent |
| `0007_profile` | `account_profile` |
| `0008_project_directories` | 显式项目目录字段与目录键约束 |
| `0009_project_relocation` | `project.revision` 与 `project_rename_task` |
| `0010_rename_binding` | `source_memory_project_id` 绑定字段 |
| `0011_project_reassociation` | 归属证据与重新关联候选表 |

已发布迁移不得修改；结构变化只能新增迁移。生产启动先验证数据库为当前迁移版本；升级时显式执行 `memora db upgrade`。

## 4. 文件与历史数据

- 笔记文件：`<project_root>/<相对路径>.md`；创建使用同目录临时文件 + 硬链接/原子发布，不覆盖已有目标；存储卷需支持硬链接；更新使用预期 SHA-256 乐观并发；路径必须留在授权根目录内，拒绝 `..`、绝对路径、符号链接/联接点逃逸。
- 历史：`config/memora/history/<Project.id>/<相对路径摘要>/<时间戳>-<随机>/`，每次更新前保存当前正文，最多保留 30 份旧正文；归档、删除不删除历史。
- 索引任务快照：`config/memora/runtime/vector-job.json`，只保留最近一次，原子替换、拒绝符号链接；任务快照不含模型密钥。
- 同步边界：同步客户端只能同步用户 `project/` 子目录；`config/`、数据库、`shared-engine/`、整个 `users/` 都不得进入同步范围。
