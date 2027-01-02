# ADR-0017 锁定版 Basic Memory 引擎交付与隐藏引擎管理

- 状态：已实施（P0–P5，基线 `33ca8b3` 之后）；离线回归与静态门禁已验证，真实 Docker 构建与真实 PyPI 安装未在本次执行
- 日期：2026-12-26
- 关联：Obsidian `项目文档/Memora/plans/archive/2026-12-29-pinned-engine-delivery-plan.md`（已迁出仓库）、ADR-0002、ADR-0011、ADR-0015

## 背景

此前平台允许管理员在后台从 PyPI 选择任意 Basic Memory（BM）版本在线安装，并在用户机执行重型沙箱预检。随着 BM 版本与平台接口、索引和配置耦合加深，任意版本组合带来了不可验证的兼容风险，同时 900 秒总时长硬超时、无持久化下载缓存和弱网重试体验也影响了本机首次安装。

## 决策

### 1. 平台锁定单一 Basic Memory 版本

- `backend/memora/infrastructure/runtime/environments.py` 定义唯一锁定版本 `PINNED_ENGINE_VERSION`（当前 `1.1.0`）及 `pinned_engine_version()`；`packages.py` 重导出该常量，`Dockerfile` 的 `ARG BASIC_MEMORY_VERSION` 由一致性单测强制与之一致。
- `POST /api/installation/{install|upgrade}` 的 `version` 参数变为可选：显式传入非锁定版本返回 422（`detail="引擎版本由平台锁定，仅支持同步当前受支持版本。"`），未传时自动同步锁定版本；`execute_switch` 内部同样拒绝非锁定目标（错误码 `version_locked`）。
  - **已被 ADR-0018（S2）取代**：上述 Web 写入口已退役，固定返回 401/403/410 且无副作用；受控目标校验仍在启动自动同步与 `engine_switch` 内部保留。
- `GET /api/installation` 与 `GET /api/installation/local` 不再访问 PyPI：返回 `latest_version=pinned`、`versions=[pinned]`、`update_available = bool(current and current != pinned)`，离线毫秒级响应。底层 `packages.releases()` 作为 CI 工具保留，并继续有直接单测。
- `GET /api/admin/engine/status` 增量返回 `pinned_version`、`sync_required`、`auto_sync_enabled`；`GET /api/admin/overview` 的 `basic_memory` 同步包含 `pinned_version`、`sync_required`、`environment` 与 `maintenance`。
- BM 仍运行在独立 venv 中，绝不写入 `pyproject.toml`：`basic-memory` 与平台 `mcp` 依赖冲突，且 ADR-0011 的单 wheel 原地升级无法携带跨平台二进制依赖。

### 2. Docker 镜像内置只读引擎环境

- 镜像运行阶段以构建参数安装锁定版本到 `/opt/memora-engine`，设置 `MEMORA_BUNDLED_ENGINE_DIR=/opt/memora-engine`，`root:root` 属主和 `a+rX` 权限；`platform` 用户只读可执行。
- `bundled_environment()` 严格校验：绝对路径、非符号链接/联接点、目录存在、不在 `data_root/users` 内、解释器目录非链接、`python` 为文件、能读出合法 `environment_version`；失败只记录不含路径的 warning 并回退到受管安装流程。
- `RuntimePointer` 保持 `schema_version=1` 向后兼容，新增 `source: "managed" | "bundled"` 与可空 `environment_id`：`managed` 必须有规范化 UUID，`bundled` 必须为 `None`。`new_bundled_pointer()` 写入 `source="bundled"`。
- 解析优先级：有指针时按 `source` 解析（`managed` 严格校验目录与版本；`bundled` 仅接受版本等于指针版本或等于 `PINNED_ENGINE_VERSION` 且 `>= pointer.version` 的内置环境，拒绝未锁定的更高版本，缺失则报告 `missing` 以便本机恢复而非永久 `invalid_pointer`）；无指针时旧 `basic-memory-runtime` 存在优先，其次使用版本 `<= PINNED_ENGINE_VERSION` 的 bundled 环境（保证旧容器 ADR-0011 升级期间旧内置引擎不断服并保留回滚锚点，同时拒绝高于锁定版本的未验证内置引擎），再否则为 missing。
- Docker 升级场景：旧卷里 managed/legacy `1.1.0` 遇到新镜像 bundled `1.2.0` 时，由同步任务把 bundled 作为免下载候选源，仍完整走恢复点、停旧进程、写 bundled 指针、业务复验与失败自动回滚；旧容器内 ADR-0011 升级新 wheel 锁定 `1.2.0` 时 bundled 仍为 `1.1.0`，自动回落到数据卷内受管安装。

### 3. Windows/Linux 本机启动后台自动同步（策略 B）

- 模块级默认开关 `_AUTO_SYNC_DEFAULT = False` 与 `set_auto_sync_default()` 位于 `application/installations.py`（`app.py` 转出）；真实 `memora` CLI 在启动 uvicorn 前开启，直接导入 `memora.app` 的离线 `TestClient` 测试保持默认关闭，且不写 `os.environ`。
- `should_auto_sync_engine()` 优先读取 `MEMORA_AUTO_SYNC_ENGINE`（兼容 `BMP_`）的显式真假值，未设置时使用默认开关。
- `InstallationService.ensure_pinned_engine()` 仅在自动同步开启、当前非 `invalid_pointer`、活动版本不等于锁定版本、无运行中/维护阻断任务、且持久任务不是 `interrupted` 也不是同一锁定目标已 `failed`/`rolled_back`（含取消后的 `failed` + `error="cancelled"`）时提交后台任务；严格遵循 ADR-0002 不重放约束，失败后由管理员在「平台概览」手动重试。
- lifespan 只启动后台任务，不等待任务完成，不阻塞平台提供服务。

### 4. 空闲无输出超时、持久化 pip 缓存与取消

- 取消 900 秒总时长一刀切：`packages._run()` 维护单调时钟 `last_activity`，stdout 收到非空字节或 `_observe_writes` 检测到新的 `.dist-info/RECORD`（包落盘）都会刷新；仅当 `idle_timeout`（默认 300 秒，`MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT`，下限 30）无进展时抛出 `idle_timeout`。
- `MEMORA_ENGINE_INSTALL_TIMEOUT`（默认 7200 秒，设为 0 表示仅受空闲超时约束）保留为总时长安全兜底；建空 venv 使用 180 秒超时。Windows/Linux 在超时或 `CancelledError` 时都杀掉并回收子进程。
- pip 参数增加 `--timeout 60 --retries 5`；子进程环境默认注入 `<DATA_ROOT>/pip-cache`（由 `project_storage.RuntimeEnvironments.pip_cache_dir`/`ensure_pip_cache_dir()` 唯一构造）、`MEMORA_ENGINE_PIP_INDEX_URL` 与 `MEMORA_UPDATE_PROXY`（映射为 `HTTPS_PROXY`/`HTTP_PROXY`），绝不覆盖显式 `PIP_CACHE_DIR`、`PIP_INDEX_URL`、`HTTPS_PROXY`/`HTTP_PROXY`，也不修改父进程 `os.environ` 或写入日志/事件。
- 新增管理员接口 `POST /api/installation/cancel`：仅管理员（401/403），仅 `queued`/`candidate_install` 阶段且未进入维护窗口可取消，否则 409；取消写入 `status="failed"`、`error="cancelled"`、`failed_stage` 记录当前阶段，清理未激活候选环境并释放安装锁，可立即重新提交。
  - **已被 ADR-0018（S2）取代**：该后台取消接口已退役（管理员 410、其他 401/403，无副作用）；任务取消能力仅作内部维护与关停保护保留。

### 5. 用户机裁剪重型预检

- `execute_switch(..., run_preflight: bool = False)` 默认跳过用户机在线重型沙箱预检，改为 30 秒内执行 `[python, "-c", "import basic_memory"]` 的轻量导入验证（失败清理候选环境并报告 `preflight_unverified`）。既有 `engine_preflight.py`、`engine_switch.py`、`engine_recovery.py`、`preflight.py` 及离线/opt-in 测试保留，`run_preflight=True` 仍执行完整 `EnginePreflightService` 流程供 CI/回归使用。
- 首次安装（无有效旧解释器且不存在既有本地引擎数据库 `memory.db`）跳过恢复点创建（向导预先写入的 `config.json` 不阻断首次安装，包含 PostgreSQL 首次部署），写入指针后执行工作区业务复验；失败时回退指针并清理候选。跨版本升级完整保留恢复点、停旧进程、切换、业务复验与失败自动回滚。恢复点来源快照新增 `bundled` 字段并兼容旧记录。

### 6. 隐藏引擎管理界面并收口到平台概览与共享引擎设置

- 移除侧边栏「引擎管理」入口；`/admin/engine` 重定向 `/admin` 以保留旧书签；`Page` 类型移除 `"versions"`；登录、初始化、路由守卫均指向 `/admin` 或 `admin`。
- 「平台概览」承接引擎状态：当前版本、平台锁定版本、环境来源（内置引擎/受管环境/兼容环境）、指针/维护告警、就绪态完全只读；待同步/失败/中断/回滚态提供不传版本的「立即同步引擎」/「重试同步」按钮；运行中展示进度并在候选安装阶段提供二次确认取消；任务进入终态后自动刷新概览。
  - **已被 ADR-0018（S2）取代**：平台概览改为完全只读，只展示状态、任务 ID、进度、失败/维护原因与恢复提示；同步/重试/取消按钮、旧选版页和前端写状态已移除。
- `SharedMaintenance` 迁至「共享引擎设置」（`Settings.vue`，条件 `shared && user?.is_admin`）；共享模式保存向量模型后跳转 `engineSettings`。`engineStatus.ts` 补充 `bundled`、`idle_timeout`、`cancelled`、`version_locked` 与更新后的 `timeout` 文案。

## 后果

- 管理员无法再从 PyPI 选择任意版本；BM 升级只能随新版 Memora 发布推动，但所有部署（Docker/本机/共享/独立/升级/回滚）共享同一锁定版本与验证路径。
- Docker 部署零在线下载即可就绪；本机弱网安装具备落盘进展感知、持久缓存、镜像/代理与候选阶段取消能力。
- 离线 `TestClient(app)` 测试默认不启动后台同步，不触发真实 pip 或联网；底层预检与恢复模块全部保留。

## 实施验证

- 新增 `tests/test_pinned_engine.py` 覆盖常量与 Dockerfile 版本一致性、pip-cache 受管路径、`RuntimePointer` 新旧 JSON 与非法组合、bundled 环境路径/符号链接拒绝、五种解析优先级、`environment_status` 新字段及 bundled 指针写入。
- `tests/test_installations.py` 覆盖空闲超时/缓慢输出/落盘刷新/总超时/取消回收子进程、pip 缓存与镜像代理透传、候选取消与锁释放、`ensure_pinned_engine` 状态矩阵与自动同步开关优先级。
- `tests/test_engine_switch.py` 覆盖默认轻量导入、`run_preflight=True` 预检保留、首次安装跳过空恢复点与失败回退、bundled 免下载切换、跨版本恢复点与回滚、非锁定版本拒绝；`tests/test_app.py` 覆盖 422 锁定校验、取消接口权限与阶段 409、status/overview 新字段、lifespan 自动同步开关。
- 前端 `tests/navigation.test.ts`、`tests/installation.test.ts`、`tests/engine.test.ts` 覆盖 `/admin/engine` 重定向与侧边栏隐藏、取消与锁定版本提交、平台概览只读/重试/取消/终态刷新、共享设置页保留维护入口。
- 未验证：真实 `docker build` 与容器启动命中 `/opt/memora-engine` 零下载；真实 PyPI/国内镜像源的 Windows/Linux 本机全量安装与空闲超时实测；真实跨版本 BM 升级与回滚 opt-in 演练（`tests/test_live_engine_upgrade.py`，需显式环境变量）。
