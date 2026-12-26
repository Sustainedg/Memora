# Memora 知识引擎（Basic Memory）接口化重构执行方案

**基于仓库 `f8bd91a` · E0–E4 已实施并提交（`b19c5b7`）；真实 BM 集成待 opt-in 补验，二期 `EngineUpgradePort` 待实施；文末含逐阶段交接记录**

本文是 [ADR-0015](../decisions/0015-knowledge-engine-interface.md) 的配套可执行工程手册。目标是在**零数据库迁移、零存量目录变更、零外部 API 破坏**的前提下，将 Memora 日常业务链路中散落的 Basic Memory（下文简称 BM）耦合统一收口为一个清晰、可维护、可测试的知识引擎防腐层接口（`KnowledgeEngine`）。

所有新模块、接口、契约测试与 AST 守卫规则均为**待实现项**。本方案已由架构决策拍板锁定范围：

| 决策项 | 已确认选择 | 对实现的直接约束 |
| --- | --- | --- |
| **1. 首轮范围** | **仅收口日常业务主链路（E0–E4）** | 收口检索、向量统计、代理、项目登记/迁移、配置、索引与运行时；**不重构** C1/C2 引擎安装、预检、受控切换与恢复点体系 |
| **2. 受限 HTTP 代理** | **保留为可选兼容能力（`EngineProxyPort`）** | `/api/workspace/projects/{project_id}/memory/{path}` 与 `/api/memory/{path}` 继续工作，改为经 `engine.proxy` 转发，受 `capabilities.supports_http_proxy` 控制 |
| **3. 核心目标** | **降低 BM 自身维护与升级适配成本** | **不改数据库表结构、不新增 Alembic 迁移**；沿用 `memory_project_id` / `memory_project_name`；在 BM 适配层内建立 `dialect.py` 吸收版本差异 |
| **4. 交付节奏** | **按 E0 → E4 逐步实施与验证** | 每步先补失败/契约测试再重构，每步跑定向测试与标准门禁，严禁一步大爆炸重写 |

---

## 1. 给执行模型（DeepSeek）的指令

直接将下列指令连同本文及 `docs/decisions/0015-knowledge-engine-interface.md` 交给执行模型：

> 在当前仓库按 `docs/任务计划/engine-interface-execution-plan.md` 与 `docs/decisions/0015-knowledge-engine-interface.md` 实施重构。开始前先阅读 `AGENTS.md`、`docs/功能文档/coding-standards.md`、`docs/功能文档/architecture.md`，运行 `git status --short` 并记录 `HEAD`。逐项核对当前源码调用链，保留无关改动。严格按 `E0 → E1 → E2 → E3 → E4` 顺序推进，每次只做一个编号，先补失败或契约测试再改实现，每步通过验证后再进入下一步。严禁修改数据库已发布迁移、严禁新增数据库迁移、严禁修改 BM 源码、严禁删减测试或为消除报错放宽 Ruff/ESLint/架构守卫规则、严禁重构 C1/C2 升级切换模块（`engine_preflight.py`、`engine_switch.py`、`engine_recovery.py`、`installations.py`、`packages.py`、`environments.py`、`preflight.py`）。`BasicMemoryRuntime` 与 `memora/manager.py` 必须共享同一套进程表与锁状态，绝不允许状态分裂。全部测试只使用临时目录与临时数据库，不触碰本机用户数据；不得以 `FakeEngine` 或 mock 代替真实 BM 集成验收，未执行的真实集成项必须如实标为未验证。每完成一步或上下文不足时，按本文第 7 节输出交接记录。

### 1.1 明确禁止混做事项

- 禁止顺手重构 `engine_preflight.py`、`engine_switch.py`、`engine_recovery.py`、`installations.py`、`infrastructure/runtime/packages.py`、`infrastructure/runtime/environments.py`、`infrastructure/runtime/preflight.py`。
- 禁止修改前端功能行为（除验证 `pnpm check/build/test` 通过外，本轮不改前端 UI 契约）。
- 禁止修改既有 HTTP API 路径、状态码、错误码含义或响应字段（`GET /api/admin/engine/status` 允许在 E4 增量补充只读的 `engine` 能力摘要字段，且不得删除或重命名任何既有字段）。
- 禁止新增或修改任何 Alembic 迁移文件。
- 禁止把路径片段拼接移出 `infrastructure/project_storage.py`。

---

## 2. 已核对的现有代码入口与五大防踩坑清单

### 2.1 当前全部 BM 耦合落点（基线 `f8bd91a`）

以下路径相对 `backend/memora/`，执行前请用源码二次核实：

| 归属阶段 | 现有文件 | 当前直接依赖的 BM / 底层细节 | 改造目标 |
| --- | --- | --- | --- |
| **E1** | `infrastructure/notes/views.py` | 混合了纯本地文件/图谱/预览逻辑 + 直连 SQLite/PG 查 `project` 与 `search_vector_chunks` 表 | 拆分为纯本地 `infrastructure/notes/local_views.py` 与引擎内 `basic_memory/db_inspector.py` |
| **E1** | `infrastructure/notes/adapter.py`、`application/search.py`、`application/agent_memory.py` | `search.py` 直接导入 `httpx`、`BasicMemoryAdapter`、`resolve_project_bindings` 并处理 BM 内部 `int id` 与单/多项目路由差异 | 改为只调用 `engine.search.search(...)`，本地预览与图谱走 `local_views.py` + `filesystem.py` |
| **E1** | `api/workspace.py`、`api/admin.py` | `workspace.py` 直接 `httpx` 转发 `/v2/projects/{memory_project_id}/{path}`、`resolve_project_bindings`、`workspace_summary`；`admin.py` 直接调 `workspace_summary` 拿向量统计 | 代理委托 `engine.proxy`；向量统计委托 `engine.indexing.vector_stats`；绑定解析委托 `engine.registry` |
| **E2** | `infrastructure/config.py`、`infrastructure/runtime/registry.py`、`application/workspace_settings.py` | BM `config.json` 读写、`memora-placeholder`、`/v2/projects/...` PATCH/sync/status、几十个 BM 配置键与范围常量 | 迁入 `basic_memory/config_store.py` 与 `basic_memory/registry_client.py`，经 `engine.config` / `engine.registry` 暴露 |
| **E2** | `application/projects.py`、`application/provisioning.py`、`application/accounts.py`、`application/initialization.py` | 直接调用 `workspace_configs`、`read_project_registry`、`resolve_basic_memory_project_id`、`update_project_path`、`sync_registry`、`project_index_status`、`provision_workspace_database` | 改为依赖注入 `KnowledgeEngine`（`engine.registry`、`engine.config`、`engine.runtime`） |
| **E2** | `api/settings.py`、`api/auth.py` | 直接导入 `workspace_configs`、`WORKSPACE_SETTING_*` | 经 `engine.config` 读取 schema/配置并注入 `AccountService` |
| **E3** | `manager.py`、`application/embedding.py`、`worker.py`、`runtime_server.py` | 模块级全局进程表/锁、子进程 uvicorn 启动、worker 调用 `bm reindex` 与 `create_embedding_provider` | 收口至 `basic_memory/runtime.py` + `basic_memory/indexing_adapter.py` + `basic_memory/worker.py` + `basic_memory/runtime_server.py`；`manager.py` 降级为指向默认 `BasicMemoryRuntime` 的薄转发层 |
| **E3** | `application/indexing.py`、`application/agent_memory.py`、`api/dependencies.py`、`api/workspace.py`、`api/admin.py`、`api/settings.py`、`api/projects.py`、`api/auth.py`、`api/agents.py`、`app.py` | 10+ 处直接 `from memora.manager import ...` | 全部改为访问注入的 `engine.runtime`（及 `engine.indexing`） |
| **保留不动（明确豁免）** | `application/engine_preflight.py`、`application/engine_switch.py`、`application/engine_recovery.py`、`application/installations.py`、`application/updates.py`、`infrastructure/runtime/{packages,environments,preflight,releases}.py` | C1/C2 升级预检恢复与平台自升级 | 本轮不重构；继续经 `manager.py` 薄转发层共享同一份 `BasicMemoryRuntime` 状态 |

### 2.2 五大防踩坑硬约束（执行必读）

1. **坑 1：`domain/` 严格禁止导入 `pathlib`**
   - 现有 `tests/test_architecture.py` 的 `forbidden("domain", ...)` 已明确禁止 `pathlib`、`os`、`shutil`、`subprocess`、`sqlite3`、`httpx`、`basic_memory`、`fastapi`、`sqlalchemy`。
   - **正确做法**：`domain/engine.py` 只放纯 Python 类型（`str`/`int`/`bool`/`frozenset`/`dataclass`/`StrEnum`/异常类），**不导入 `pathlib`**。凡是带 `Path` 字段的端口 DTO（`ProjectRegistrationSpec`、`EngineProjectBinding`、`AuthorizedSearchProject`）与 `Protocol`，统一放在 `application/ports/engine.py`。
2. **坑 2：受管路径拼接只能留在 `infrastructure/project_storage.py`**
   - 现有 `tests/test_architecture.py` 的 `test_paths_are_built_only_by_storage_objects` 会拦截任何其他文件拼接 `"basic-memory"`、`"config"`、`"empty"`、`"history"`、`"logs"`、`"memory.db"`、`"notes"`、`"project"`、`"projects"`、`"runtime"`、`"shared-engine"`、`"users"`、`"vector-job.json"`。
   - **正确做法**：`infrastructure/engines/basic_memory/storage.py` 只能调用 `project_storage.py` 与 `infrastructure/runtime/layout.py` 提供的显式存储对象，不得自行拼接受管目录名。
3. **坑 3：`BasicMemoryRuntime` 与 `manager.py` 绝对不能锁/进程状态分裂（防脑裂）**
   - 因为 C1/C2 升级模块与 `updates.py` 在本轮仍调用 `memora.manager`，若 `BasicMemoryRuntime` 自建一套 `_api_processes` / `_switch_maintenance` / `_install_lock` 而不与 `manager.py` 共享，切换维护窗口与 `stop_workspace_apis()` 将彻底失效！
   - **正确做法**：`BasicMemoryRuntime` 持有全部实例字段；`infrastructure/engines/basic_memory/runtime.py` 暴露默认实例（或 `manager.py` 通过 `bind_runtime(runtime)` 绑定到装配好的同一个 `BasicMemoryRuntime` 实例），`manager.py` 的所有函数直接委托该实例方法。测试里若需要独立隔离，可直接实例化新的 `BasicMemoryRuntime()` 或 `FakeEngine()`。
   - 同时保留既有 `tests/test_manager.py`、`tests/test_engine_switch.py` 对 `manager._api_processes` 等内部属性的访问兼容性（若测试直接读写它们，可通过让默认实例的容器对象与 `manager.py` 导出引用同一 `dict`/`set`/`Lock` 对象，或按测试实际访问方式平滑兼容，切勿删改现有测试断言来迁就实现）。
4. **坑 4：`application/initialization.py` 的 `asyncpg` 用途区分**
   - `initialization.py` 导入 `asyncpg` 是用于**首次部署向导初始化平台 PostgreSQL 数据库**（ADR-0009），不是为了直连 BM 引擎表；它在 E2 只需要把 `WorkspaceConfigStore` 换成 `engine.config` / `engine.registry`，无需强拆平台建库逻辑。因此在 E4 的架构守卫中，如需限制 `application/` 导入 `asyncpg`，须对 `application/initialization.py` 注明原因豁免（或将其建库辅助收敛至 `infrastructure/db/initialization.py`）。
5. **坑 5：`views.py` 拆分时严守“未知态不伪造 0”与“零额外 DB 连接”不变量**
   - 原 `views.py` 的两个关键行为不可退化：
     1. `memory_project_id` 缺失、引擎数据库不存在或表/列读取失败时，必须返回 `VectorStats.unknown()`（`{"total": None, "ready": None, "pending": None, "available": False}`），绝不能返回 `0`。
     2. `GET /api/workspace/storage` 每次请求最多批量查一次引擎注册表（`resolve_bindings(scope, ready_roots)`），不得退化成 N+1 查询；且整个接口不得启动引擎。

---

## 3. 目标目录结构与接口契约规范

### 3.1 目标目录布局

```text
backend/memora/
├── domain/
│   └── engine.py                         # 纯领域值对象、EngineCapabilities、EngineError（严禁 import pathlib）
├── application/
│   └── ports/
│       ├── __init__.py
│       └── engine.py                     # 5 核心 + 1 可选代理 Protocol + Path DTO + KnowledgeEngine
└── infrastructure/
    ├── notes/
    │   ├── filesystem.py                 # 保持不变：平台 Markdown 正文与版本历史
    │   ├── local_views.py                # 新增：从 views.py 拆出的纯本地文件统计、预览、安全遍历、wikilink 图谱
    │   ├── views.py                      # 过渡兼容壳（仅转出供未重构 C1/测试引用，E4 确认最小保留面）
    │   └── adapter.py                    # 过渡兼容壳或缩减为纯本地笔记读取助手（不含 BM HTTP）
    └── engines/
        ├── __init__.py
        ├── factory.py                    # 装配 KnowledgeEngine（默认 BasicMemoryEngine，支持注入 FakeEngine）
        ├── fake.py                       # 纯内存 FakeEngine（供契约测试与 API 隔离单测）
        └── basic_memory/
            ├── __init__.py               # build_basic_memory_engine(...) -> KnowledgeEngine
            ├── dialect.py                # BM 版本方言与协议适配（HTTP 路径/方法、DB project_id 列类型等）
            ├── storage.py                # EngineScope <-> UserStorage / SharedEngineStorage 映射桥
            ├── runtime.py                # BasicMemoryRuntime（实现 EngineRuntimePort，唯一进程/锁真相源）
            ├── runtime_server.py         # 子进程 uvicorn 入口（原 memora/runtime_server.py 内容迁入，原文件留薄入口）
            ├── worker.py                 # 子进程 reindex / embedding 检查入口（原 memora/worker.py 内容迁入，原文件留薄入口）
            ├── config_store.py           # 实现 EngineConfigPort + BM config.json 原子读写与配置 Schema
            ├── db_inspector.py           # 受控只读 SQLite / PostgreSQL 查询 BM project 与 vector 表
            ├── registry_client.py        # 实现 ProjectRegistryPort（整合 config_store + db_inspector + HTTP sync/patch/status）
            ├── search_client.py          # 实现 SearchEnginePort（整合绑定校验 + HTTP QUERY + 越界拒绝）
            ├── indexing_adapter.py       # 实现 IndexingPort（worker 调度 + db_inspector 向量统计）
            └── proxy_client.py           # 实现 EngineProxyPort（isolated 人类项目代理转发）
```

> **关于 `runtime_server.py` 与 `worker.py` 路径兼容**：如果外部测试或已有脚本引用了 `backend/memora/runtime_server.py` 或 `backend/memora/worker.py`，可在原位置保留薄包装脚本转发到 `memora.infrastructure.engines.basic_memory.*`，并在新代码里显式指向新脚本路径。

### 3.2 `domain/engine.py` 精确规范（严禁导入 `pathlib`）

- 枚举与值对象：
  - `EngineDeploymentMode(StrEnum)`: `ISOLATED = "isolated"`, `SHARED = "shared"`
  - `EngineCapabilities(frozen=True)`:
    - `engine_id: str`（BM 固定 `"basic_memory"`）
    - `display_name: str`（BM 固定 `"Basic Memory"`）
    - `modes: frozenset[EngineDeploymentMode]`
    - `search_modes: frozenset[IndexMode]`
    - `supports_vector_reindex: bool = True`
    - `supports_embedding_check: bool = True`
    - `supports_runtime_restart: bool = True`
    - `supports_managed_upgrades: bool = True`（供只读状态展示；首轮仍由 C1/C2 现有服务承担）
    - `supports_http_proxy: bool = True`（`shared` 模式下运行时按策略拒绝）
  - `EngineScope(frozen=True)`:
    - `scope_id: str`（`workspace.id` 或 `"shared-engine"`）
    - `mode: EngineDeploymentMode`
    - `owner_id: str | None = None`
    - `workspace_data_dir: str | None = None`
  - `VectorStats(frozen=True)`: `total: int | None`, `ready: int | None`, `pending: int | None`, `available: bool`，提供类方法 `known(total, ready)`、`unknown()` 和 `to_dict()`。
  - `EngineRuntimeStatus(frozen=True)`: `running: bool`, `installing: bool = False`, `maintenance: bool = False`, `reason: str | None = None`。
  - `EngineSearchHit(frozen=True)`: `project_id: str`, `file_path: str`, `score: float | None = None`。
  - `EmbeddingProbeConfig(frozen=True)`: `provider: str`, `model: str`, `api_key: str | None = None`, `api_base: str | None = None`, `dimensions: int | None = None`。
  - `ProjectIndexSnapshot(frozen=True)`: `total_files: int | None`, `files_on_disk: int | None`, `phase: str | None`, `last_indexed_at: str | None`, `stages: dict[str, dict[str, object]]`, `observed_files: dict[str, dict[str, object]]`。
  - `ProxyResponse(frozen=True)`: `status_code: int`, `content: bytes`, `media_type: str | None`, `headers: dict[str, str]`。
- 统一错误层次（全部继承 `EngineError(RuntimeError)`，带安全 `code: str` 属性）：
  - `EngineUnavailableError`
  - `EngineBusyError`
  - `EngineMaintenanceError`
  - `EngineBindingMismatchError`
  - `EngineUnsupportedCapabilityError`
  - `EngineSemanticUnavailableError`
  - `EngineEmbeddingError`
  - `EngineEmbeddingDimensionError(EngineEmbeddingError)`
  - `EngineSettingsInvalidError(EngineError, ValueError)`

### 3.3 `application/ports/engine.py` 精确规范

- 带 `Path` 的端口 DTO：
  - `ProjectRegistrationSpec(frozen=True)`: `project_id: str`, `engine_key: str`, `root_path: Path`, `is_default: bool`, `state: str`
  - `EngineProjectBinding(frozen=True)`: `external_id: str`, `root_path: Path`, `internal_ref: str | int | None = None`
  - `AuthorizedSearchProject(frozen=True)`: `project_id: str`, `external_id: str`, `root_path: Path`
- 端口 `Protocol` 方法清单（精确覆盖现有全部业务调用，不凭空多造无用方法）：
  1. **`EngineRuntimePort`**：
     - `set_pre_start_hook(hook: Callable[[EngineScope], Awaitable[bool]] | None) -> None`
     - `is_running(scope: EngineScope) -> bool`
     - `running_url(scope: EngineScope) -> str | None`（仅限极少数内部/状态判断；业务层尽量避免依赖 URL）
     - `ensure_ready(scope: EngineScope) -> Awaitable[EngineRuntimeStatus]`
     - `restart(scope: EngineScope) -> Awaitable[bool]`
     - `stop_all() -> Awaitable[None]`
     - `is_switch_maintenance_active() -> bool`
     - `is_index_claimed(scope: EngineScope) -> bool`
     - `claim_index(scope: EngineScope) -> bool`
     - `release_index(scope: EngineScope) -> None`
     - `is_installed() -> Awaitable[bool]`（用于 `restart` 作业校验解释器存在性，屏蔽 `runtime_python` 与 `RuntimeSelectionInvalid`）
     - `maintenance_session(scope: EngineScope) -> AbstractAsyncContextManager[None]`
  2. **`ProjectRegistryPort`**：
     - `initialize_scope(scope: EngineScope, initial_root: Path, database_settings: dict[str, str]) -> Awaitable[None]`
     - `publish_projects(scope: EngineScope, projects: Sequence[ProjectRegistrationSpec], *, reset: bool = False) -> Awaitable[None]`
     - `registered_path_keys(scope: EngineScope) -> Awaitable[set[str]]`
     - `registered_entries_by_path_key(scope: EngineScope) -> Awaitable[dict[str, str]]`（供 `ProjectService` 启动对账和缺失目录启动门禁核对）
     - `read_bindings(scope: EngineScope) -> Awaitable[list[EngineProjectBinding] | None]`
     - `resolve_bindings(scope: EngineScope, roots: set[Path]) -> Awaitable[dict[Path, EngineProjectBinding]]`
     - `sync_registry(scope: EngineScope) -> Awaitable[None]`
     - `relocate_project(scope: EngineScope, external_id: str, target_root: Path) -> Awaitable[None]`
     - `index_status(scope: EngineScope, external_id: str) -> Awaitable[ProjectIndexSnapshot]`
     - `normalize_path_key(path: Path | str) -> str`
  3. **`SearchEnginePort`**：
     - `search(scope: EngineScope, targets: Sequence[AuthorizedSearchProject], query: str, mode: IndexMode, *, multi_project: bool) -> Awaitable[list[EngineSearchHit]]`
  4. **`IndexingPort`**：
     - `check_embedding(scope: EngineScope, config: EmbeddingProbeConfig) -> Awaitable[None]`
     - `reindex_project(scope: EngineScope, engine_key: str, *, full: bool) -> Awaitable[None]`
     - `vector_stats(scope: EngineScope, external_id: str | None) -> Awaitable[VectorStats]`
  5. **`EngineConfigPort`**：
     - `setting_schema() -> dict[str, object]`（返回 `defaults`、`bounds`、`choices` 等供 `/api/setup/config` 与校验使用）
     - `validate_settings(values: dict[str, object]) -> dict[str, object]`
     - `read_raw_config(scope: EngineScope) -> Awaitable[dict[str, object]]`
     - `read_embedding_view(scope: EngineScope) -> Awaitable[dict[str, object]]`
     - `read_settings_view(scope: EngineScope) -> Awaitable[dict[str, object]]`
     - `update_settings(scope: EngineScope, changes: dict[str, object], remove_keys: tuple[str, ...] = ()) -> Awaitable[dict[str, object]]`
     - `requires_vector_rebuild(scope: EngineScope, current_config: dict[str, object], changes: dict[str, object]) -> Awaitable[bool]`
     - `resolve_embedding_probe(current_config: dict[str, object], changes: dict[str, object], remove_keys: tuple[str, ...]) -> EmbeddingProbeConfig`
     - `database_backend(scope: EngineScope) -> Awaitable[str]`
     - `workspace_database_settings(workspace_id: str) -> dict[str, str]`
     - `provision_workspace_database(workspace_id: str) -> Awaitable[dict[str, str]]`
     - `initial_wizard_values(model_preset: str, *, embedding_model: str | None, dimensions: int | None, api_base: str | None, api_key: str | None, rerank: bool) -> dict[str, object]`（隔离 `initialization.py` 中的 BM 键名）
  6. **`EngineProxyPort`（可选）**：
     - `forward_project_request(scope: EngineScope, external_id: str, *, method: str, path: str, query_params: list[tuple[str, str]], headers: dict[str, str], body: bytes) -> Awaitable[ProxyResponse]`
  7. **`KnowledgeEngine`（组合门面）**：
     - 持有 `capabilities`、`runtime`、`registry`、`search`、`indexing`、`config`、`proxy: EngineProxyPort | None = None`、`upgrades: object | None = None`。
     - 提供纯辅助构造：`scope_for_workspace(workspace) -> EngineScope` 与 `shared_scope() -> EngineScope`。

### 3.4 `basic_memory/dialect.py`（BM 版本兼容方言）

集中封装所有容易随 BM 上游版本变化的协议细节，严禁散落到其他文件：
- HTTP 路由构造：`search_project_url(base, external_id)`、`search_scoped_url(base)`、`patch_project_url(base, external_id)`、`sync_registry_url(base)`、`project_status_url(base, external_id)`、`proxy_project_url(base, external_id, subpath)`、`health_openapi_url(base)`。
- HTTP 搜索方法常量（当前 `"QUERY"`）与 payload 构造（`text`、`retrieval_mode`、`project_ids`）及响应字段解析校验。
- 健康检查断言函数：`is_healthy_openapi_payload(payload)`（校验 `info.title == "Basic Memory API"`）。
- DB Schema 兼容检测辅助：SQLite/PostgreSQL 下 `search_vector_chunks.project_id` 为整型或文本型时的连接键/参数选择，集中收拢在 `dialect.py` + `db_inspector.py`。
- CLI / Worker 命令契约：集中管理 `bm reindex --project <name> --search --embeddings [--full]` 与 embedding provider 测试协议。

---

## 4. 分步执行手册（E0 → E4）

每步必须严格执行：**先写失败测试 / 契约测试 → 最小化重构 → 跑定向回归 → 跑标准门禁检查 → 记录交接**。

### E0：建立端口契约、组合根与内存替身（零行为变更）

**目标**：建立所有接口与 `FakeEngine`，在组合根完成依赖注入准备，不改变任何现有业务行为。

**具体任务**：
1. 新增 `backend/memora/domain/engine.py`（注意：零 `pathlib` / 框架导入）。
2. 新增 `backend/memora/application/ports/__init__.py` 与 `backend/memora/application/ports/engine.py`。
3. 新增 `backend/memora/infrastructure/engines/__init__.py`、`fake.py`、`factory.py` 和 `basic_memory/__init__.py`、`dialect.py`、`storage.py`。
   - E0 阶段 `basic_memory/` 可以先以薄适配器包装现有模块实现（在 E1–E3 逐步把真实逻辑迁入并移除旧耦合）。
4. 新增 `tests/test_engine_contract.py`：
   - 定义 `EngineContractMixin`（验证 `EngineCapabilities`、`VectorStats.unknown()` 不伪造 0、`SearchEnginePort` 授权范围外命中抛 `EngineBindingMismatchError`、`ProjectRegistryPort` 发布/隔离/路径重绑定、`EngineRuntimePort` 锁互斥与维护态语义）。
   - 用 `FakeEngine` 跑通整套契约测试。
   - 增加 `domain/engine.py` 边界检查确认不触犯 `tests/test_architecture.py`。

**验收命令**：
```bash
PYTHONPATH=backend PYTHONUTF8=1 python -m unittest tests.test_engine_contract tests.test_architecture -v
```

---

### E1：收口检索、向量统计与受限 HTTP 代理

**目标**：切断 `application/search.py`、`application/agent_memory.py`、`api/workspace.py`、`api/admin.py` 对 `httpx`、BM HTTP 路由、BM 内部 `int id` 和直连查库 SQL 的直接依赖。

**具体任务**：
1. **先补失败/回归测试**：
   - 在 `tests/test_engine_contract.py` 增加针对 `BasicMemorySearchClient` 的单元测试（验证单项目与多项目响应中出现非授权 `project_id` 或 `project_external_id` 时抛 `EngineBindingMismatchError`，且上层映射为 `ProjectRegistryUnavailable` / HTTP 409）。
   - 增加 `EngineProxyPort` 关闭（`proxy=None` 或 `supports_http_proxy=False`）时返回 404/403 的测试，以及正常转发保留 `accept-query` 头与剔除 `authorization`/`host`/`content-length` 头的回归测试。
   - 增加 `VectorStats` 在缺失 `external_id` 或 DB 不可读时返回 `available=False`（非 0）的测试。
2. **拆分 `views.py`**：
   - 新增 `backend/memora/infrastructure/notes/local_views.py`，迁入纯本地函数：`safe_markdown_files`、`_graph`、`workspace_graph`、`project_activity`、本地 `local_project_summary`（只算 `notes`、`storage_bytes`、`previews`，不碰引擎 DB 和 config）。
   - 新增 `backend/memora/infrastructure/engines/basic_memory/db_inspector.py`，迁入 SQLite/PostgreSQL 只读查表逻辑（`project` 与 `search_vector_chunks`），结合 `dialect.py` 处理列类型兼容。
   - 保留 `infrastructure/notes/views.py` 作为过渡兼容转发壳（供未重构的 `engine_preflight.py` 与既有测试调用，避免破坏 C1/C2）。
3. **实现 `search_client.py`、`proxy_client.py` 与 `indexing_adapter.py`（统计部分）**：
   - `basic_memory/search_client.py` 实现 `SearchEnginePort`：内部通过 `db_inspector` 解析授权项目的 `(external_id, internal_id)` 并与传入 `AuthorizedSearchProject.external_id` 一一校验，决定调 `/v2/projects/{uuid}/search/` 或 `/v2/search/`，二次校验响应中的 `project_id`/`project_external_id`，把 `httpx.HTTPError` / `OSError` / `ValueError` 转换为 `EngineUnavailableError` / `EngineBindingMismatchError`。
   - `basic_memory/proxy_client.py` 实现 `EngineProxyPort`。
4. **改造调用方**：
   - `application/search.py`：仅依赖 `KnowledgeEngine`（`engine.search.search(...)`）+ 本地安全预览读取（`local_views.py` + `filesystem.py`），**彻底删除 `import httpx` 与 `BasicMemoryAdapter` 耦合**。
   - `application/agent_memory.py`：本地 list/search/graph 直接使用本地轻量只读封装，不再依赖 BM 适配器类。
   - `api/workspace.py`：
     - `/workspace/vector-job`、`/dashboard` 改用 `local_views` + `engine.indexing.vector_stats(...)` + `engine.config.database_backend(...)`。
     - `/workspace/storage` 改用 `engine.registry.resolve_bindings(...)`（确保单次批量查询，不启动引擎）。
     - `_proxy_project_memory` 改为委托 `engine.proxy.forward_project_request(...)`，**彻底删除 `api/workspace.py` 中的 `import httpx` 与 `/v2/projects/` 拼接**。
   - `api/admin.py`：`/admin/overview` 的向量统计改用 `local_views` + `engine.indexing.vector_stats(...)`。

**验收命令**：
```bash
PYTHONPATH=backend PYTHONUTF8=1 python -m unittest tests.test_engine_contract tests.test_scoped_search tests.test_chinese_search tests.test_graph tests.test_workspace tests.test_shared_engine tests.test_app tests.test_architecture -v
```

---

### E2：收口项目登记、目录迁移绑定与引擎配置

**目标**：彻底切断 `application/projects.py`、`application/provisioning.py`、`application/accounts.py`、`application/initialization.py`、`api/settings.py`、`api/auth.py` 对 `workspace_configs`、`registry.py`、`views.py`、`WORKSPACE_SETTING_*` 的直接依赖。

**具体任务**：
1. **先补失败/回归测试**：
   - 在 `tests/test_engine_contract.py` 补 `ProjectRegistryPort` 契约测试：包含 `isolated` 与 `shared` 发布、未授权条目隔离（`memora_isolated_projects`）、无活动项目占位（`memora-placeholder`）、缺失目录不发布、`relocate_project` 路径更新、`index_status` 归一化与异常转 `EngineUnavailableError`。
   - 补 `EngineConfigPort` 契约测试：包含未知配置键拒绝、越界拒绝、修改 `api_base` 未更新 `api_key` 拒绝、`requires_vector_rebuild` 判断、`initial_wizard_values` 各预设映射。
   - 补基于 `FakeEngine` 的 `ProjectService` 集成测试（验证创建、改名、归档/恢复、重新关联流程可脱离真实 BM 文件格式跑通）。
2. **迁入配置与登记实现**：
   - 新增 `backend/memora/infrastructure/engines/basic_memory/config_store.py`：迁入原 `infrastructure/config.py` 与 `application/workspace_settings.py` 的 BM 配置规则，实现 `EngineConfigPort`（包含 `workspace_database_settings`、`provision_workspace_database`、`initial_wizard_values`）。
   - 新增 `backend/memora/infrastructure/engines/basic_memory/registry_client.py`：整合 `config_store`、`db_inspector` 与原 `infrastructure/runtime/registry.py`（经 `dialect.py`），实现 `ProjectRegistryPort`。
   - 保留 `infrastructure/config.py` 与 `infrastructure/runtime/registry.py` 为过渡转发壳（供未重构的 `engine_preflight.py` 与既有测试使用）。
3. **改造应用层与路由层**：
   - `application/projects.py`：构造函数注入 `engine: KnowledgeEngine`（保留可选默认装配兼容现有直接实例化 `ProjectService` 的测试），全面替换 `workspace_configs`、`read_project_registry`、`resolve_basic_memory_project_id`、`registry_key`、`update_project_path`、`sync_registry`、`project_index_status` 为 `self._engine.registry.*` / `self._engine.config.*`。
   - `application/provisioning.py` 与 `application/accounts.py`：不再接收 `WorkspaceConfigStore` 或导入 `provision_workspace_database`，改为接收 `KnowledgeEngine`（调用 `engine.config.provision_workspace_database` 与 `engine.registry.initialize_scope`）。
   - `application/initialization.py`：通过 `engine.config.initial_wizard_values(...)` 与 `engine.registry.initialize_scope(...)` / `engine.config.update_settings(...)` 完成首次向导初始化，不再直接导入 `WorkspaceConfigStore`。
   - `api/settings.py` 与 `api/auth.py`：通过 `engine.config` 读取配置视图、Schema 与注入 `AccountService`。

**验收命令**：
```bash
PYTHONPATH=backend PYTHONUTF8=1 python -m unittest tests.test_engine_contract tests.test_config_publication tests.test_project_relocation tests.test_storage_layout tests.test_fresh_storage tests.test_initialization tests.test_workspace tests.test_shared_engine tests.test_app -v
```

---

### E3：运行时生命周期实例化解耦与索引维护收口

**目标**：将 `manager.py` 的全局进程表和锁收口为 `BasicMemoryRuntime` 实例，同时通过薄转发层与未重构的 C1/C2 升级模块共享同一状态；将 `embedding.py`、`worker.py`、`runtime_server.py` 与 `indexing.py` 收口至 `engine.runtime` 和 `engine.indexing`。

**具体任务**：
1. **先补失败/回归测试**：
   - **关键防脑裂测试**：验证通过 `manager.enter_switch_maintenance()` 进入维护窗口后，`engine.runtime.is_switch_maintenance_active()` 立即为 `True`，所有业务写入接口（笔记、项目、配置、Agent、注册）返回 409；反之通过 `engine.runtime.claim_index(scope)` 占用索引锁后，`manager.claim_install()` 返回 `False`；`manager.stop_workspace_apis()` 能正确停止经 `engine.runtime.ensure_ready(scope)` 启动的引擎进程。
   - 验证两个独立的 `BasicMemoryRuntime()` 实例之间互不干扰状态。
   - 验证 `BasicMemoryIndexingAdapter` 遇到损坏指针（`RuntimeSelectionInvalid`）或缺失解释器时，统一抛出 `EngineUnavailableError`，并由 `indexing.py` / `api/settings.py` 精确映射为既有 `runtime_missing` / HTTP 409。
2. **实现 `BasicMemoryRuntime` 与 `BasicMemoryIndexingAdapter`**：
   - 新增 `backend/memora/infrastructure/engines/basic_memory/runtime.py`：实现 `EngineRuntimePort` + C1/C2 兼容内部协调方法（`claim_install`、`release_install`、`install_execution`、`candidate_reservation`、`enter_switch_maintenance`、`leave_switch_maintenance`、`switch_operator`、`claim_platform_update`、`release_platform_update`、`running_engine_keys`、`workspace_environment`、`runtime_python` 等），全部持有在实例属性上。
   - 将 `runtime_server.py` 与 `worker.py` 迁入 `infrastructure/engines/basic_memory/`（原顶层保留薄入口脚本以兼容任何路径引用）。
   - 补全 `basic_memory/indexing_adapter.py`：迁入原 `application/embedding.py` 的 worker 进程调用逻辑，结合 `db_inspector` 完整实现 `IndexingPort`。
   - **改写 `backend/memora/manager.py` 为薄兼容转发层**：持有并委托给默认 `BasicMemoryRuntime` 实例（由 `factory.py` 装配同一个实例注入给 `BasicMemoryEngine`），确保与未重构的 `engine_preflight.py`、`engine_switch.py`、`installations.py`、`updates.py` **100% 共享锁与进程状态**。
3. **清理全部业务层对 `memora.manager` 的直接导入**：
   - `application/indexing.py`：不再导入 `memora.manager` 与 `EmbeddingService` 具体实现，改为注入 `KnowledgeEngine`，全部通过 `engine.runtime`、`engine.indexing`、`engine.config` 编排。
   - `application/projects.py`、`application/agent_memory.py`：全部改用注入的 `engine.runtime`。
   - `api/dependencies.py`、`api/workspace.py`、`api/admin.py`、`api/settings.py`、`api/projects.py`、`api/auth.py`、`api/agents.py`、`app.py`：全面改为通过 `KnowledgeEngine`（`engine.runtime`）操作 `ensure_ready`、`restart`、`stop_all`、`is_running`、`is_switch_maintenance_active`、`set_pre_start_hook`。

**验收命令**：
```bash
PYTHONPATH=backend PYTHONUTF8=1 python -m unittest tests.test_engine_contract tests.test_manager tests.test_index_jobs tests.test_vector_engine tests.test_concurrency tests.test_engine_switch tests.test_installations tests.test_engine_preflight tests.test_updates tests.test_app -v
```

---

### E4：机械化架构守卫封口、状态透出与文档同步

**目标**：用静态 AST 守卫永久锁死新边界，增量暴露只读能力摘要，验证 `FakeEngine` 全链路 API 隔离并同步项目文档。

**具体任务**：
1. **加固 `tests/test_architecture.py`（含正反例测试）**：
   - 新增引擎边界 AST 检查 `test_engine_interface_boundaries`：
     - `domain/`、`application/`、`api/` 严禁导入 `memora.infrastructure.engines.basic_memory`（以及任何具体引擎实现子包，仅 `app.py` 与 `infrastructure/engines/factory.py` 可装配）。
     - `api/`（零豁免！）与 `application/` 严禁导入：`memora.manager`、`memora.infrastructure.config`、`memora.infrastructure.runtime.registry`、`memora.infrastructure.notes.adapter`、`httpx`、`sqlite3`、`asyncpg`、`basic_memory`。
     - 显式声明**首轮最小豁免表**（每项附单行理由注释，后续二期收口后移除）：
       - `application/engine_preflight.py`（C1 引擎预检，首轮未重构）
       - `application/engine_switch.py`（C2 引擎切换，首轮未重构）
       - `application/engine_recovery.py`（C2 恢复点，首轮未重构）
       - `application/installations.py`（C2 安装任务编排，首轮未重构）
       - `application/updates.py`（平台自升级协调锁，首轮未重构）
       - `application/initialization.py`（仅豁免 `asyncpg`，用于首次向导初始化平台 PostgreSQL 数据库；禁止其导入 `manager`/`workspace_configs`/`httpx`/`basic_memory`）
   - 为每条新规则编写**反例单元测试**（包含别名导入、函数内局部导入、`from ... import ...`），证明规则确实能拦截违规代码。
2. **增补端到端 `FakeEngine` 隔离验收测试**：
   - 在 `tests/test_engine_contract.py`（或新 `tests/test_engine_isolation.py`）中用 `FakeEngine` 替换引擎装配到 FastAPI 应用，跑通双用户多项目 CRUD、Agent 私有/共享权限、单/多项目索引检索隔离、向量统计未知态、代理开关与维护窗口 409 拦截。
3. **只读能力透出（向后兼容增量）**：
   - 在 `GET /api/admin/engine/status` 响应中增量补充 `engine: {"id": ..., "display_name": ..., "capabilities": ...}`（不改动或删除任何既有字段，保持 `Cache-Control: no-store` 且不触发外网/启动）。
4. **文档同步**：
   - 更新 `docs/功能文档/architecture.md` 第 1 节“当前实现”与第 6/7 节，区分已完成的一期日常业务接口化现状与留待二期的 `EngineUpgradePort` 目标。
   - 更新 `docs/decisions/0015-knowledge-engine-interface.md` 状态字段，如实记录已验证项与未验证项。

**最终验收命令**：
1. 完整仓库标准门禁：
   ```bash
   python scripts/check.py
   ```
2. 若本地具备 BM 运行时环境（显式 opt-in），运行真实 BM 集成回归（不以 `FakeEngine` 代替真实集成验收）：
   ```bash
   MEMORA_TEST_RUNTIME_ROOT=<临时或测试runtime目录> PYTHONPATH=backend PYTHONUTF8=1 python -m unittest tests.test_live_runtime tests.test_relocation_live tests.test_live_engine_upgrade -v
   ```
3. 静态卫生检查：
   ```bash
   git diff --check
   ```

---

## 5. 失败路径与隔离验收矩阵

依据 `docs/功能文档/coding-standards.md` 合并检查要求，本次重构完成后必须提供以下场景的自动化证据：

| 场景类别 | 必测失败路径 / 隔离断言 |
| --- | --- |
| **授权与检索隔离** | 两用户跨工作区项目、同工作区双 Agent 私有/共享项目、显式无效/归档 ID 不回落默认；模拟 BM 响应返回越界 `project_id` 或 `project_external_id` 时整次检索拒绝（409），绝不返回部分结果 |
| **离线与未知态语义** | BM 未安装、未启动、损坏指针或 DB 不可读时：本地笔记读写与图谱正常；向量统计返回 `available=False`（非 0）；索引检索返回受控 503/409 而非 500 |
| **锁一致与防脑裂** | `manager.enter_switch_maintenance()` 触发后，全部经 `engine.runtime` 守护的业务写路由返回 409；`engine.runtime.claim_index` 与 `manager.claim_install` / `manager.claim_platform_update` 互相互斥 |
| **项目迁移与归属保护** | 目录改名与外部改名重新关联保留原 `memory_project_id`；已绑定目录缺失时拒绝普通发布、不自动重建目录；`GET /api/workspace/storage` 不启动引擎且单次请求批量查表 |
| **可选代理边界** | `isolated` 模式人类代理正常转发并过滤敏感请求头；`shared` 模式、Agent 凭证或 `engine.proxy is None` 时明确拒绝 |
| **架构守卫反例** | 构造 `application/` 与 `api/` 违规导入 `basic_memory`、`manager`、`httpx`、`sqlite3`、`workspace_configs` 及 `domain/` 导入 `pathlib` 的反例，守卫均准确报错 |

---

## 6. 风险与回滚策略

- **分阶段可回滚**：E0–E4 每一步完成后均保持全量既有测试与 `scripts/check.py` 通过，且零数据库迁移，任何单步出现问题可直接按步回退而不影响数据。
- **过渡期兼容壳控制**：`manager.py`、`infrastructure/config.py`、`infrastructure/runtime/registry.py`、`infrastructure/notes/views.py` 在首轮保留薄转发壳，专为未重构的 C1/C2 模块与历史单元测试服务；**禁止在业务新代码中再次引入对这些兼容壳的导入**（由 E4 AST 守卫强制拦截）。
- **macOS 环境既有测试限制**：参考 `docs/任务计划/storage-bm-execution-plan.md` 既有记录，若在 macOS 下运行全量 `unittest`，`test_project_relocation` 中依赖 Linux `renameat2` 的既有条目及个别 `/var` 符号链接测试可能出现既有环境失败；执行者必须在交接记录中把“本次改动相关的定向全绿证据”与“既有环境限制”严格分开报告，绝不删减或跳过测试。

---

## 7. 交接记录模板（供执行模型每步追加）

每完成一个阶段（E0 / E1 / E2 / E3 / E4）或上下文接近上限时，请在本文末尾按以下格式追加记录：

```markdown
### <阶段编号> 交接记录（YYYY-MM-DD，基线 <git-short-sha>）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已完成编号、下一步待做编号、工作树是否干净 |
| 实际变更 | 新增/修改文件清单及核心职责变化（确认无 DB 迁移、未改动 C1/C2 升级模块） |
| 执行证据 | 逐条列出实际运行的命令、通过/失败/跳过计数与耗时 |
| 真实集成 | 是否运行真实 BM 集成测试；模拟边界与未验证项（严禁把 FakeEngine 标为真实 BM 通过） |
| 架构守卫 | `tests/test_architecture.py` 通过情况及新增豁免（如有）与反例验证结果 |
| 风险和下一步 | 遗留风险、待人工复审项及下一轮入口 |
```

### E0 交接记录（2026-12-25，基线 f8bd91a）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已完成 E0，下一步待做 E1；工作树有本轮新增未跟踪文件与原有两份未跟踪文档，未提交 |
| 实际变更 | 新增 `backend/memora/domain/engine.py`（纯领域值对象、能力、状态与统一错误层次，零 `pathlib`/框架导入）；新增 `backend/memora/application/ports/engine.py`（5 核心端口、可选 `EngineProxyPort`、Path DTO、`KnowledgeEngine` 与 `scope_for_workspace`/`shared_scope`）；新增 `backend/memora/infrastructure/engines/{__init__,fake,factory}.py` 与 `basic_memory/{__init__,dialect,storage}.py`（`FakeEngine` 内存替身、组合根、BM 协议方言与存储桥）；新增 `tests/test_engine_contract.py`（`EngineContractMixin` 契约与 Fake 跑通，另含 domain 边界与 ports 隔离检查）。无数据库迁移，未改动 C1/C2 升级模块，未改动前端/API 行为 |
| 执行证据 | `PYTHONPATH=backend PYTHONUTF8=1 .venv/bin/python -m unittest tests.test_engine_contract tests.test_architecture -v`：13 个测试全部通过（0 失败/0 跳过，约 0.22s）；`ruff check` 与 `ruff format --check` 覆盖全部新增文件通过 |
| 真实集成 | 未运行真实 BM 集成测试；本阶段仅以 `FakeEngine` 验证端口契约，真实 BM 验收待后续阶段及显式 opt-in 环境执行 |
| 架构守卫 | `tests.test_architecture` 5 项全部通过；新增 domain `pathlib`/禁用导入边界测试与 application ports 不导入 concrete engine/httpx/fastapi 反例检查，未放宽既有规则、无新增豁免 |
| 风险和下一步 | 交接点为新增模块已通过契约测试；E1 先补 `BasicMemorySearchClient`/代理/向量统计失败与契约测试，再拆分 `views.py`、实现 `db_inspector.py`/`local_views.py` 并改造搜索、工作区与管理员路由；factory 仍待 E1–E3 补齐具体适配器模块后方可装配默认引擎 |

### E1 交接记录（2026-12-25，基线 f8bd91a）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已完成 E0、E1，下一步待做 E2；工作树有本轮新增/修改未跟踪文件与两份原有未跟踪文档，未提交 |
| 实际变更 | 新增 `infrastructure/notes/local_views.py`、`infrastructure/engines/basic_memory/{db_inspector,search_client,proxy_client,indexing_adapter,config_store,registry_client,runtime}.py`；`views.py` 改为过渡转发壳（本地视图走 `local_views`，引擎查表走 `db_inspector`）；`adapter.py` 保持过渡兼容；`application/search.py` 改用注入/默认 `KnowledgeEngine.search` 并本地读预览；`application/agent_memory.py` 改用本地只读封装；`api/workspace.py` 图表/统计/存储注册/代理改走 `local_views` + `engine.indexing.vector_stats` + `engine.config.database_backend` + `engine.registry.resolve_bindings` + `engine.proxy`，删除 `httpx` 与 BM 路由/表直接耦合；`api/admin.py` 概览向量统计走引擎端口；`ProjectService` 增加可选 `engine` 注入与 `engine` 属性；`basic_memory/dialect.py`/`storage.py` 支撑真实适配器；`tests/test_engine_contract.py` 增加搜索单/多项目编号与外部标识校验、代理开关与请求头过滤/`accept-query` 保留、向量统计未知态、检索错误映射测试；`tests/test_scoped_search.py` 两个上层映射测试适配为新引擎边界（未删减断言意图）。为 E1 接线补齐了 `config_store`/`registry_client`/`runtime` 的过渡实现，E2/E3 继续迁入真实逻辑并移除旧壳耦合。无数据库迁移，未改动 C1/C2 升级模块 |
| 执行证据 | `PYTHONPATH=backend PYTHONUTF8=1 .venv/bin/python -m unittest tests.test_engine_contract tests.test_scoped_search tests.test_chinese_search tests.test_graph tests.test_workspace tests.test_shared_engine tests.test_app tests.test_architecture`：87 个测试，失败 1、跳过 4，耗时约 10.1s；唯一失败 `test_scoped_search.ScopedResultTests.test_order_and_deduplication` 已在基线 `f8bd91a` 临时 worktree 复现（macOS `/var` 符号链接环境既有失败，非本次改动引入）；`ruff check backend tests scripts` 与 `ruff format --check` 全部通过。新增 E1 契约测试 16 项中 15 项通过，仅上述既有环境失败 |
| 真实集成 | 未运行真实 BM 集成测试；`test_chinese_search`（2 项）、`test_shared_engine.test_live_shared_search`、`test_app.test_live_indexed_search` 因未设置 `MEMORA_TEST_RUNTIME_ROOT` 跳过；本阶段契约为单元/模拟边界验证，不标为真实 BM 通过 |
| 架构守卫 | `tests.test_architecture` 5 项通过；未放宽规则、无新增豁免；`domain/engine.py` 零 `pathlib`/框架导入测试与 application ports 隔离反例测试保持通过 |
| 风险和下一步 | 既有 macOS `/var` 符号链接测试失败与未设置真实运行时的跳过项已单独记录；E2 先补 `ProjectRegistryPort`/`EngineConfigPort` 契约与 `FakeEngine` 的 `ProjectService` 集成测试，再将配置/登记规则迁入 `config_store.py`/`registry_client.py`，改造 `projects.py`、`provisioning.py`、`accounts.py`、`initialization.py`、`api/settings.py`、`api/auth.py` 并保留过渡转发壳与 C1/C2 兼容 |

### E2 交接记录（2026-12-25，基线 f8bd91a）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已完成 E0、E1、E2，下一步待做 E3；工作树有本轮新增/修改未跟踪文件与两份原有未跟踪文档，未提交 |
| 实际变更 | `basic_memory/config_store.py` 迁入原 `infrastructure/config.py` 的 config.json 原子读写/项目映射同步规则、原 `application/workspace_settings.py` 的配置 Schema/范围/校验规则，并实现完整 `EngineConfigPort`（视图、更新、`requires_vector_rebuild`、`resolve_embedding_probe`、数据库配置/建库、向导值）；`infrastructure/config.py` 改为转发壳并保持 `WorkspaceConfigStore`/`workspace_configs` 兼容引用；`basic_memory/registry_client.py` 整合 config/db_inspector/HTTP sync/patch/status 与方言，补充模块级 HTTP 辅助；`infrastructure/runtime/registry.py` 改为转发壳（保留给 C1/C2/历史测试）；删除已迁空的 `application/workspace_settings.py`；`application/projects.py` 构造支持注入 `engine`，全面改用 `engine.config`/`engine.registry`/`engine.runtime`（保留默认装配与既有测试可打的过渡封装，移除对 config/runtime.registry/notes.views/manager 的直接导入）；`application/provisioning.py`、`accounts.py`、`initialization.py` 改为由引擎端口完成建库/初始化/用户向导配置，`api/settings.py`/`api/auth.py` 改为经 `engine.config` 读取视图/Schema/校验并注入 `AccountService`；`tests/test_engine_contract.py` 新增真实 `BasicMemoryRegistryClient` 与 `BasicMemoryConfigStore` 契约测试（隔离/共享发布、占位、授权条目隔离、路径重定位、状态归一化与异常映射、配置校验/密钥保护/重建判断/向导预设/视图往返）及 `FakeEngine` + `ProjectService` 集成测试（创建、改名、归档恢复、离线重新关联）。无数据库迁移，未改动 C1/C2 升级模块。注：`test_project_relocation` 的 `resolve_project_bindings` 兼容校验与 `_verify_registry` 旧签名兼容保留以覆盖既有回归测试 |
| 执行证据 | `tests.test_engine_contract` 28 项全部通过（含 E0–E2 契约与 Fake 集成，约 2.2s）；`tests.test_config_publication` 12 项通过；`tests.test_storage_layout` 24 项通过；`tests.test_fresh_storage` 6 项通过；`tests.test_initialization` 8 项通过/1 跳过（PostgreSQL opt-in）；`tests.test_workspace` 7 项通过；`tests.test_shared_engine` 2 项中 1 通过/1 跳过；`tests.test_app` 48 项通过/1 跳过；`tests.test_architecture` 5 项通过；`ruff check backend tests scripts` 与 `ruff format --check` 全部通过。`tests.test_project_relocation` 81 项运行结果为 34 个既有失败（1 failure + 33 errors），与基线 `f8bd91a` 临时 worktree 在 macOS 上运行得到的失败计数完全一致，均来自 Linux `renameat2` 原子改名不可用（`StorageCapabilityUnavailable`），非本次改动引入；另因本机存在未跟踪的 `platform-data` 配置，合并命令中先导入 `test_project_relocation` 会先缓存 `memora.settings` 导致 `test_app` 环境错位，故上述模块按独立进程验证（全量 `scripts/check.py` 的 discovery 顺序会把 `test_app` 提前，后续 E4 最终门禁再统一运行） |
| 真实集成 | 未运行真实 BM 集成测试；PostgreSQL 初始化测试与 live shared/app 搜索测试因未提供显式 opt-in 环境跳过；FakeEngine 集成测试仅作为契约/隔离验证，不标为真实 BM 通过 |
| 架构守卫 | `tests.test_architecture` 5 项通过；无新增豁免、未放宽规则；application 层暂保留的过渡封装通过 `factory` 获取默认引擎/低层 HTTP 辅助，未直接导入 `infrastructure.config`/`runtime.registry`/`manager`/`notes.views`/`httpx` |
| 风险和下一步 | 既有 macOS `renameat2` 与真实运行时 opt-in 跳过项继续单独记录；E3 先补防脑裂测试（`manager.enter_switch_maintenance` 与 `engine.runtime` 互见、`claim_index`/`claim_install` 互斥、`stop_workspace_apis` 能停止经 `engine.runtime` 启动的进程、两个 `BasicMemoryRuntime` 实例相互隔离、损坏指针/缺失解释器统一 `EngineUnavailableError`），再将 `manager.py` 状态迁入 `BasicMemoryRuntime` 并保留薄转发层、迁移 `runtime_server.py`/`worker.py`、补全 `BasicMemoryIndexingAdapter`，并清理 `indexing.py`/`agent_memory.py`/各 API 路由对 `memora.manager` 与具体 embedding 实现的直接导入 |

### E3 交接记录（2026-12-25，基线 f8bd91a）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已完成 E0–E3，下一步待做 E4；工作树有本轮新增/修改未跟踪文件与原有未跟踪文档，未提交 |
| 实际变更 | `basic_memory/runtime.py` 重写为唯一进程/端口/锁/维护窗口/安装与平台升级锁状态持有者并实现全部 `EngineRuntimePort` 方法，保留 C1/C2 协调接口；`memora/manager.py` 改为薄兼容转发模块（`default_runtime()` 同一状态，运行时属性读写与临时 patch 备份恢复，`POSTGRES_ADMIN_URL` 转发配置模块）；新增 `basic_memory/runtime_server.py` 与 `basic_memory/worker.py`（原顶层文件变薄入口）；`basic_memory/indexing_adapter.py` 迁入 worker 进程检查/重建逻辑实现完整 `IndexingPort`，损坏指针/缺失解释器统一 `EngineUnavailableError`；`application/indexing.py` 改用 `engine.runtime`/`engine.indexing`/`engine.config`（不再导入 `manager`/`EmbeddingService`/`views`），增加兼容 `embedding` 桥接对象以保留既有测试 patch 点；`application/embedding.py` 改为引擎适配器的轻量兼容壳并复用统一错误层次；`application/agent_memory.py`、`application/projects.py` 及 `api/{dependencies,workspace,admin,settings,auth,agents,projects}.py`、`app.py` 全部改经 `engine.runtime`/默认运行时执行维护检查、启动、重启、停止、预启动发布与平台升级互斥；`api/settings.py` 精确映射引擎 embedding 错误为既有 409/422/502/504；`tests/test_engine_contract.py` 增加运行时共享与隔离契约测试（维护窗口、索引/安装/平台升级锁互斥、进程表停止、双实例隔离、损坏指针与缺失解释器映射）；`tests/test_project_relocation.py` 一处 patch 目标更新为 `memora.manager.*` 转发层（未删减断言）。无数据库迁移，未改动 C1/C2 升级模块源码 |
| 执行证据 | `tests.test_engine_contract` 33 项全部通过（约 1.45s）；`tests.test_manager` 5 项通过；`tests.test_index_jobs` 3 项通过；`tests.test_engine_preflight` 51 项通过；`tests.test_engine_switch` 16 项通过；`tests.test_installations` 8 项通过；`tests.test_updates` 27 项通过；`tests.test_app` 48 项通过/1 跳过（live 搜索）；`tests.test_shared_engine` 1 通过/1 跳过（live）；`tests.test_vector_engine` 1 项按 opt-in 跳过。`tests.test_project_relocation` 81 项为 1 failure + 33 errors，与基线 `f8bd91a` 完全相同（macOS `renameat2` 既有环境限制）；`tests.test_concurrency` 11 项中 2 个 `NotePathInvalid` 错误亦与基线一致（macOS `/var` 符号链接既有环境限制）；`tests.test_architecture` 5 项通过；`ruff check backend tests scripts` 与 `ruff format --check` 通过 |
| 真实集成 | 未运行真实 BM 集成测试；`test_vector_engine`、`test_shared_engine` live、`test_app` live 搜索因未提供 `MEMORA_TEST_RUNTIME_ROOT` 跳过；本阶段验证为契约/模拟边界与既有离线回归，不标为真实 BM 通过 |
| 架构守卫 | `tests.test_architecture` 通过；未放宽规则、无新增豁免；新增运行时共享测试验证 `manager` 与 `BasicMemoryRuntime` 状态不分裂；C1/C2 模块与 `manager` 转发层继续共享同一实例 |
| 风险和下一步 | 既有 macOS `renameat2`/`/var` 失败与真实运行时 opt-in 跳过项已单独记录；E4 先补 `tests/test_architecture.py` 引擎边界 AST 守卫与正反例（`domain/application/api` 禁导入具体引擎，`api` 零豁免、`application` 仅按最小豁免表放行 C1/C2/初始化 asyncpg），再补 `FakeEngine` 全链路 API 隔离测试、`/api/admin/engine/status` 增量只读能力摘要，最后同步 `architecture.md`/ADR-0015 状态并运行 `python scripts/check.py`、真实运行时 opt-in 回归（如本地具备）与 `git diff --check` |

### E4 交接记录（2026-12-25，基线 f8bd91a）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已完成 E0–E4 全部编号；工作树未提交，包含本轮新增/修改文件与原有未跟踪文档（另有与本轮无关的未跟踪 `docs/demos/` 保持原样未动） |
| 实际变更 | `tests/test_architecture.py` 新增 `test_engine_interface_boundaries`：禁止 `domain/application/api` 导入具体引擎实现子包（`basic_memory`/`fake`），`api/` 零豁免与 `application/` 禁止导入 `manager`/`infrastructure.config`/`runtime.registry`/`notes.adapter`/`httpx`/`sqlite3`/`asyncpg`/`basic_memory`，显式最小豁免 C1/C2 五模块与 `initialization.py` 仅 `asyncpg`，并新增别名/函数内局部导入/`from ... import` 反例测试；新增 `tests/test_engine_isolation.py` 在独立子进程临时数据目录中用 `FakeEngine` 装配 FastAPI 应用，覆盖双用户多项目 CRUD 与跨用户拒绝、Agent 私有/共享读写授权矩阵、单/多项目搜索与越界命中 409 拒绝、向量统计未知态、代理转发与关闭开关、只读管理员能力摘要不启动引擎、维护窗口全部业务写入 409；`/api/admin/engine/status` 增量补充 `engine: {id, display_name, capabilities}` 并保持 `Cache-Control: no-store` 与既有字段不变；更新 `docs/功能文档/architecture.md` 第 1/6/7 节与 `docs/decisions/0015-knowledge-engine-interface.md` 状态及实施验证状态章节（如实区分已验证离线项与未验证真实集成/既有 macOS 限制）。无数据库迁移，未改动 C1/C2 升级模块、前端行为与既有 API 契约 |
| 执行证据 | 最终完整仓库门禁：`PATH="$PWD/.tools/bin:$PATH" .venv/bin/python scripts/check.py`（等价激活虚拟环境后 `python scripts/check.py`）：前端 `lint`/`format:check`/`test`（11 文件 66 测试全通过）/`build` 通过；`ruff check backend compat tests scripts` 与 `ruff format --check` 通过（129 files formatted）；`unittest discover -s tests` 共 410 项：5 failures + 35 errors + 23 skipped。全部失败均已在基线 `f8bd91a` 临时 worktree 复现同计数：`test_project_relocation` 34（Linux `renameat2` 不可用）、`test_concurrency` 2（macOS `/var` 符号链接）、`test_scoped_search` 1（macOS `/var`）、`test_fresh_install_drill.DataRootFallbackTests` 3（macOS `/var`）；无非基线失败。定向验证：`tests.test_architecture tests.test_engine_contract tests.test_engine_isolation tests.test_manager tests.test_index_jobs tests.test_app` 97 项通过（1 live opt-in 跳过）；`git diff --check` 通过 |
| 真实集成 | 未运行真实 BM 集成测试：本机未提供显式 `MEMORA_TEST_RUNTIME_ROOT` 等 opt-in 环境，相关 live/向量/PostgreSQL 用例按跳过处理，不把 `FakeEngine` 结果标为真实 BM 通过；E4 计划中的真实回归命令需在具备测试运行时的环境显式执行 |
| 架构守卫 | `tests/test_architecture.py` 7 项全部通过：既有 domain/路径/配置守卫保持，新增引擎边界规则与反例测试通过；API 零豁免、application 最小豁免表与 `domain/engine.py` 零 `pathlib`/框架导入已验证；未删减测试、未放宽检查规则 |
| 风险和下一步 | 首轮日常业务接口化完成；遗留风险为 C1/C2 升级/预检/恢复/安装与平台自升级仍通过 `manager.py` 薄转发壳访问同一 `BasicMemoryRuntime`（受控过渡态，二期以 `EngineUpgradePort` 收口并移除兼容壳与豁免）；macOS 既有 `renameat2`/`/var` 失败与真实运行时 opt-in 未验证项需在 Linux/CI 或显式测试运行时环境补验 |

### 复审意见修复记录（2026-12-25，基线 f8bd91a）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 已针对独立复审的 P0/P1/P2 意见完成修复，E0–E4 仍为完成状态，工作树未提交 |
| 实际变更 | P0-1：`storage_for_scope` 恢复始终使用显式/默认部署根校验 `UserStorage.for_workspace`，不再从待校验路径反推 `data_root`。P0-2：`ProjectService`/`IndexService`/`search.py` 删除 `_engine_explicit` 双分支与生产兼容调用，所有方法统一调用 `KnowledgeEngine` 端口；生产装配 `dependencies.projects` 显式注入 `default_engine(DATA_ROOT)`；删除 `factory.py` 中 6 个非端口透传函数；测试侧新增 `tests/legacy_engine.py` 作为仅测试使用的 `EngineRuntimePort/ProjectRegistryPort` 兼容适配器，并把 `tests/test_project_relocation.py`、`test_concurrency.py` 的旧 mock patch 迁移到该适配器或真实端口（断言意图保持不变），`test_app.py` 两处失效 mock 断言改为拦截 `engine.runtime.ensure_ready`/`engine.search.search`；删除 `api/workspace.py` 无调用者的 `ensure_api_server` 死代码。P1-4：`search.py` 移除兼容性重复查库与生产分支，本地预览读取改用 `asyncio.to_thread`。P1-5：`BasicMemoryRegistryClient._rows` 直接使用 `config_store` + `db_inspector`，不再反向导入 `notes.views`。P1-6：`build_basic_memory_engine(root)` 为每个引擎创建独立 `BasicMemoryConfigStore(root)`，不再篡改全局单例 `data_root`；`default_runtime(data_root)` 只做首次绑定，不同 root 返回独立运行时，新增显式 `bind_runtime` 供装配根绑定。P1-7：`BasicMemoryProxyClient` 自身拒绝 `SHARED` 作用域，`dialect.proxy_project_url` 统一 UUID 校验/规范化。P1-8：`manager.py` 仅在 `unittest.mock.patch` 调用栈内记录属性恢复备份，普通赋值不再累积恢复栈。P1-9：`AccountService`/`api/auth.py` 改为按需获取默认引擎（不再在 import 时固化），`FakeEngine.scope_for_workspace` 与 `KnowledgeEngine` 统一遵循共享模式判定。P2：`api/admin.py` 改用 `VectorStats`，`application/overview.py` 改用 `local_views.project_activity`，`tests/test_architecture.py` 将 `notes.views` 加入 application 禁导入并保留 `engine_preflight` 豁免；`KnowledgeEngine` 通过注入 `shared_mode_getter` 消除 ports 对 infrastructure 的反向导入；`api/workspace.py` 概览配置由三次读取降为一次原始读取。无数据库迁移，未改动 C1/C2 升级模块与前端行为 |
| 执行证据 | `ruff check backend compat tests scripts` 与 `ruff format --check` 全部通过（130 files formatted）；定向：`tests.test_architecture` 7/7、`tests.test_engine_contract` 33/33、`tests.test_engine_isolation` 1/1、`tests.test_manager` 5/5、`tests.test_index_jobs` 3/3、`tests.test_app` 48/48（1 live skip）、`tests.test_config_publication` 12/12、`tests.test_initialization` 8/8（1 opt-in skip）通过；`tests.test_project_relocation` 34 项既有 macOS `renameat2` 失败，失败计数与基线一致；`tests.test_concurrency` 2 项既有 `/var` 失败与基线一致。最终完整 `PATH="$PWD/.tools/bin:$PATH" .venv/bin/python scripts/check.py`：前端 lint/format/test(66)/build 通过；后端 Ruff 通过；`unittest discover` 410 项中 5 failures + 35 errors + 23 skipped，全部为基线既有 macOS 环境失败（`renameat2`、`/var`），无非基线失败；`git diff --check` 通过 |
| 真实集成 | 未运行真实 BM/PostgreSQL 集成测试（未设置显式 opt-in 环境），相关用例继续按跳过记为未验证 |
| 架构守卫 | `tests.test_architecture` 7 项通过；`application/`/`api/` 已无 `_engine_explicit` 双路径、无 `factory` 非端口透传、无 `notes.views` 直接依赖；API 零豁免，application 仅保留 C1/C2 五文件与首次向导 `asyncpg` 最小豁免 |
| 风险和下一步 | 复审 P0/P1/P2 已处理（P2-4 的 BM 配置键语义仍分布在 `api/settings.py` 的请求映射与 `indexing.py` 的模型重建判定中，后续可在保持契约不变的前提下继续收拢到配置端口）；真实运行时与 Linux `renameat2` 回归需在 CI/显式环境补验；未跟踪 `docs/demos/` 与本次无关，未改动 |
