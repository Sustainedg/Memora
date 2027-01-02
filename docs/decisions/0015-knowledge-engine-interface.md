# ADR-0015 知识引擎防腐层与 Basic Memory 接口化边界

- 状态：首轮 E0–E4 已实施（基线 `f8bd91a`）；离线契约/回归与静态边界已验证，真实 Basic Memory 集成回归未执行（需显式 opt-in 运行时）；C1/C2 升级切换与恢复点体系留待二期 `EngineUpgradePort` 收口
- 日期：2026-12-25
- 关联：`docs/功能文档/architecture.md`、`docs/功能文档/coding-standards.md`、Obsidian `项目文档/Memora/plans/archive/2026-12-26-engine-interface-execution-plan.md`（已迁出仓库）、ADR-0001、ADR-0002、ADR-0005、ADR-0007、ADR-0008、ADR-0010、ADR-0014

## 背景

Memora 的核心定位是带有多用户隔离、Project 授权边界和 Agent 接入控制面的知识管理平台，而 Basic Memory（BM）负责底层索引、向量与语义检索。

在当前实现中，虽然存在 `BasicMemoryAdapter` 与 `infrastructure/runtime/registry.py` 等局部封装，但对 BM 的耦合仍以 6 种形态散落在 30 余个后端文件中：

1. `infrastructure/notes/views.py` 直接以 `sqlite3` / `asyncpg` 读取 BM 内部表 `project` 与 `search_vector_chunks`。
2. `runtime_server.py` 与 `worker.py` 硬编码启动 `basic_memory.api.app:app`、执行 `bm reindex` CLI 并直接导入 `basic_memory` 内部模块。
3. `infrastructure/config.py`、`application/workspace_settings.py` 与 `api/settings.py` 将 BM 原生 `config.json` 结构和数十个配置键直接暴露给应用层与路由层。
4. `adapter.py`、`registry.py`、`api/workspace.py`、`manager.py` 分散拼接 BM `/v2/...` HTTP 路由、HTTP `QUERY` 方法及 `/openapi.json` 探活细节。
5. `application/projects.py`、`application/search.py`、`application/indexing.py`、`application/accounts.py` 直接感知 BM 外部 UUID 与内部自增 `int` ID 映射、进程锁及 `httpx.HTTPError`。
6. `manager.py` 以模块级全局变量持有进程、端口与维护锁，应用层与路由层多处直接导入 `memora.manager`。

上游 BM 版本演进时，上述白盒耦合会同时影响多个层次，增加维护、测试与后续扩展成本。

## 决策

### 1. 明确平台核心与知识引擎的职责边界

- **平台永久掌控（不下放给引擎接口）**：
  - 身份认证、`ActorContext`、Workspace 隔离、Project 授权矩阵与审计日志。
  - Markdown 正文权威存储、路径安全校验、SHA-256 乐观锁与版本历史（`infrastructure/notes/filesystem.py`）。
  - 纯本地离线检索、本地预览与 Wikilink 图谱（保证引擎离线或维护期间核心读写与图谱可用）。
  - 目录改名物理移动、`ProjectOwnershipEvidence` 归属证据校验与重新关联状态机（ADR-0014）。
  - 受控路径构造继续唯一归口 `infrastructure/project_storage.py`，保留既有 AST 路径守卫。
- **知识引擎防腐层统一承接（不向 `domain/`、`application/`、`api/` 泄漏）**：
  - BM 进程托管、回环端口、白名单环境变量、运行态探活与作用域维护互斥。
  - BM `config.json` 格式、`memora-placeholder` / `memora_isolated_projects` 策略与原生配置 Schema。
  - BM 内部数据库只读查表（`project` / `search_vector_chunks`）及未来向公开 HTTP API 的协议切换。
  - BM `/v2/...` HTTP 路由、HTTP `QUERY` 方法、内部自增 `int` 项目编号及 `bm reindex` / embedding worker 调度。

### 2. 首轮收口范围与明确非目标

- **首轮范围（日常业务主链路，阶段 E0–E4）**：
  - 在 `domain/engine.py` 定义纯领域值对象（不含 `pathlib` / 框架依赖）、`EngineCapabilities` 与统一 `EngineError` 错误层次。
  - 在 `application/ports/engine.py` 定义分面端口 `Protocol` 与组合门面 `KnowledgeEngine`：
    - 5 个核心必选端口：`EngineRuntimePort`、`ProjectRegistryPort`、`SearchEnginePort`、`IndexingPort`、`EngineConfigPort`。
    - 1 个可选兼容端口：`EngineProxyPort`（用于保留 `isolated` 模式下人类用户的 `/api/workspace/projects/{project_id}/memory/{path}` 与已废弃 `/api/memory/{path}`，并受 `capabilities.supports_http_proxy` 控制）。
    - 1 个预留可选槽位：`upgrades: object | None = None`（供后续轮次收口升级/预检/恢复点体系，本轮不强制实现）。
  - 在 `infrastructure/engines/basic_memory/` 下集中实现全部 BM 适配器，并建立 `dialect.py` 吸收 BM 上游 HTTP 协议与数据库 Schema 版本差异。
  - 在 `infrastructure/engines/fake.py` 提供纯内存契约替身 `FakeEngine`，并建立通用契约测试套件。
- **明确不纳入首轮范围**：
  - **C1/C2 引擎安装、候选预检、受控切换与恢复点体系暂不重构**：`application/engine_preflight.py`、`application/engine_switch.py`、`application/engine_recovery.py`、`application/installations.py`、`infrastructure/runtime/packages.py`、`infrastructure/runtime/environments.py`、`infrastructure/runtime/preflight.py` 保持现状。
  - **零数据库迁移**：首轮目标以降低 BM 自身维护与升级适配成本为主，不新增 Alembic 迁移、不新增 `engine_backend` 表列；继续复用 `project.memory_project_id`、`project.memory_project_name` 与 `project_rename_task.source_memory_project_id`。
  - **零存量目录与 API 破坏性变更**：现有数据目录布局、REST/MCP 路由路径、请求/响应字段和错误码契约保持向后兼容。

### 3. 运行时锁与进程状态的单一真相源（防脑裂约束）

- `BasicMemoryRuntime`（实现 `EngineRuntimePort`）成为进程表、回环端口、安装锁、索引维护锁、平台升级锁和切换维护窗口的**唯一状态持有者**。
- 由于未纳入首轮重构的 C1/C2 升级模块与平台升级模块（`updates.py`）仍通过 `memora.manager` 读写锁和进程状态，`memora/manager.py` 必须收敛为**薄兼容转发层**，直接委托给当前活动的 `BasicMemoryRuntime` 实例。严禁在 `manager.py` 与 `BasicMemoryRuntime` 之间各自维护独立全局状态。

### 4. 安全不变量与机械化架构守卫

- 检索接口 `SearchEnginePort.search(...)` 只接收已完成平台授权的 `AuthorizedSearchProject` 集合，只返回 `(project_id, file_path)` 命中项；适配器内部必须二次校验每条命中均归属本次授权集合，发现编号或外部标识不匹配立即抛出 `EngineBindingMismatchError` 拒绝整次请求。正文与预览仍由平台 `filesystem.py` 读取。
- 向量统计不可读取时必须返回 `VectorStats.unknown()`（`available=False`），不得伪造零值。
- 扩展 `tests/test_architecture.py`：
  - `domain/` 继续禁止导入 `pathlib`、框架、基础设施和引擎模块。
  - `application/` 与 `api/` 禁止直接导入 `memora.infrastructure.engines.basic_memory`、`memora.manager`、`memora.infrastructure.config`、`memora.infrastructure.runtime.registry`、`memora.infrastructure.notes.adapter`、`httpx`、`sqlite3`、`asyncpg`、`basic_memory`；仅为首轮未纳入重构的 C1/C2 与初始化/平台升级模块保留显式最小白名单并附带理由与违规反例测试。

## 后果

- **收益**：
  - BM 上游升级导致 API 路由、CLI 参数、配置键或内部表结构变化时，修改收敛在 `infrastructure/engines/basic_memory/`（优先落在 `dialect.py`），不再扩散至 `application/` 和 `api/`。
  - `application/projects.py`、`application/search.py`、`application/indexing.py`、`api/workspace.py` 与 `api/settings.py` 显著瘦身，不再直接依赖 `httpx`、直连 SQL 或全局进程字典。
  - 核心应用逻辑可同时由 `FakeEngine` 高速验证契约与隔离边界，并继续由真实 BM 集成测试做端到端验收。
  - 为未来接入第二套引擎或二期抽象升级体系预留了清晰的 `EngineCapabilities` 与端口边界。
- **代价与后续事项**：
  - 首轮完成后，C1/C2 升级模块仍通过 `manager.py` 转发壳访问运行时锁，属于受控过渡态，待二期收口 `EngineUpgradePort` 后彻底移除兼容壳与白名单豁免。
  - 若未来需在同一部署中切换或并存多套引擎，需另行通过版本化 Alembic 迁移引入引擎类型元数据与数据迁移方案。


## 实施验证状态（2026-12-25，基线 f8bd91a）

- **已验证（离线/模拟）**：
  - E0–E4 全部新增模块与端口契约测试通过：`tests/test_engine_contract.py`、`tests/test_engine_isolation.py` 及既有 `tests/test_architecture.py`（含新增引擎边界 AST 守卫与正反例）。
  - 既有离线回归：`test_app`、`test_config_publication`、`test_storage_layout`、`test_fresh_storage`、`test_initialization`、`test_workspace`、`test_shared_engine`、`test_manager`、`test_index_jobs`、`test_engine_switch`、`test_installations`、`test_engine_preflight`、`test_updates` 通过（按环境跳过项见执行方案交接记录）。
  - 未新增或修改 Alembic 迁移；未修改 C1/C2 源码；`domain/engine.py` 无 `pathlib`/框架导入；`api/` 引擎边界零豁免、`application/` 仅按最小豁免表放行。
- **未验证 / 既有环境限制**：
  - 未运行真实 Basic Memory 集成测试（`tests.test_live_runtime`、`tests.test_relocation_live`、`tests.test_live_engine_upgrade`、`tests.test_vector_engine` 及 live shared/app/agent 搜索均因未设置 `MEMORA_TEST_RUNTIME_ROOT` 等显式 opt-in 环境跳过）；FakeEngine 测试不得视为真实 BM 验收。
  - macOS 本机全量 `unittest discover` 仍有基线既有的 Linux `renameat2` 相关 `test_project_relocation` 失败、`/var` 符号链接相关 `test_concurrency`/`test_scoped_search`/`test_fresh_install_drill` 失败；已在基线 `f8bd91a` 临时 worktree 复现相同失败计数，非本次改动引入，未删减或跳过既有测试。
  - PostgreSQL 首次向导/建库相关 opt-in 测试未在本机执行。
