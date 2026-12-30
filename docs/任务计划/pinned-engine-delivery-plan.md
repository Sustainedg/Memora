# Memora 锁定版 Basic Memory 引擎交付与隐藏引擎管理执行方案

> **历史方案，不再按 P0 → P5 重新执行。** 本文基线为 `33ca8b3`，已落地的交付策略见 [ADR-0017](../decisions/0017-pinned-engine-delivery.md)。后台同步、重试、取消的后续调整按[修订版架构整改方案](architecture-remediation-plan.md)执行。修订目标尚待实现。

本文档定义 Memora 从「管理员自由选择 PyPI 版本在线安装与现场预检」演进为「**平台代码唯一锁定 Basic Memory（BM）版本 + Docker 镜像内置独立环境 + Windows/Linux 本机启动自动同步 + 后台隐藏引擎管理页**」的完整实施方案。

## 已拍板决策表（不可擅自更改）

| 决策项 | 已确认方案 | 对实现的硬约束 |
| --- | --- | --- |
| **1. 版本归属** | **平台唯一锁定单一 BM 版本（当前 `1.1.0`）** | 管理员不再从 PyPI 选版本升级；服务端强校验目标版本，拒绝任意非锁定版本；BM 升级只能通过发版新版 Memora 推动 |
| **2. 本机同步时机** | **选择 B：启动后后台自动开始同步** | Windows/Linux 本机首次启动或 Memora 升级后本地引擎版本落后时，后台自动触发同步；在「平台概览」看进度，失败后手动点重试；严守 ADR-0002，重启绝不自动重放 `interrupted` 或已失败/回滚/维护阻断任务 |
| **3. Docker 交付** | **需要：镜像内预装独立 BM venv** | `Dockerfile` 预建 `/opt/memora-engine` 独立虚拟环境并安装锁定版本，设置 `MEMORA_BUNDLED_ENGINE_DIR`；Docker 启动即用、0 在线下载 |
| **4. 既有底层模块** | **保留底层模块，对用户隐藏 / 转作 CI 工具** | 保留 `engine_preflight.py`、`engine_switch.py`、`engine_recovery.py`、`preflight.py` 及其离线/opt-in 测试，不删除；用户本机首次安装跳过重型沙箱预检，跨版本升级仍保留恢复点备份与自动回滚 |
| **5. 超时与弱网体验** | **用“无输出空闲超时”替代 15 分钟总时长硬超时** | 取消 900 秒总时长一刀切，改为持续监测进度（stdout 输出 + 新包落盘），仅长时间无进展才中止；增加持久化 `pip-cache`、`pip --timeout 60 --retries 5`、镜像/代理支持与候选阶段可取消 |
| **6. 管理界面收口** | **隐藏「引擎管理」菜单与选版本 UI** | 移除侧边栏「引擎管理」入口；`/admin/engine` 重定向到 `/admin`；版本状态/同步进度/重试合入「平台概览」；`SharedMaintenance`（共享引擎重建索引/重启）迁至「共享引擎设置」 |

---

## 1. 当时给执行模型的指令（已归档）

直接将以下指令连同本文交给执行模型：

> 请严格按 `docs/任务计划/pinned-engine-delivery-plan.md` 实施改造。开始前先阅读 `AGENTS.md`、`docs/功能文档/coding-standards.md`、`docs/功能文档/architecture.md`、`docs/decisions/0002-installation-jobs.md`、`docs/decisions/0011-platform-self-upgrade.md` 和 `docs/decisions/0015-knowledge-engine-interface.md`，运行 `git status --short` 并记录 `HEAD`。
> 严格按 `P0 → P1 → P2 → P3 → P4 → P5` 顺序逐阶段推进，每次只完成一个阶段，先补失败或契约测试再改实现，每步验证通过再进入下一步。
> **硬约束**：
> 1. 严禁把 `basic-memory` 合并进 `pyproject.toml`（与 `mcp==1.30.0` 直接冲突且破坏 ADR-0011 单 wheel 原地升级）；BM 必须始终运行在独立 venv。
> 2. 严禁在 `cli.py`、`settings.py`、`infrastructure/deployment.py` 中回写 `os.environ` 或调用 `os.putenv`（`tests/test_architecture.py` 有 AST 守卫）。
> 3. 严禁让既有离线单元测试（直接导入 `memora.app.app` 跑 `TestClient`）在启动时意外触发真实 `pip install` 或联网。
> 4. 严禁删除 `engine_preflight.py` 等底层预检/恢复点模块或为消除报错删减测试、放宽 Ruff/ESLint/架构守卫规则。
> 5. 严禁新增或修改任何 Alembic 迁移；全部测试只使用临时目录与临时数据库，不触碰本机用户数据。
> 6. 完成前在仓库根目录运行 `python scripts/check.py`，如实报告通过、跳过、失败和未验证项（如未执行真实 Docker 构建或真实 PyPI 安装，必须明确标为未验证）。每完成一步按文末模板输出交接记录。

---

## 2. 六大防踩坑清单（执行前必核实）

### 坑 1：严禁把 `basic-memory` 写进 `pyproject.toml`
- `pyproject.toml` 锁定 `mcp==1.30.0`，而 `basic-memory==1.1.0` 要求 `mcp<3,>=2` 并精确锁定 `fastapi[standard]==0.162.0`、`fastmcp==4.2.6`、`psycopg==3.3.1`。
- 同时，ADR-0011 的平台后台原地升级依赖单纯 Python wheel，无法携带跨平台 C/Rust 二进制依赖。
- **结论**：无论 Docker 还是 Windows/Linux 本机，BM 始终运行在独立的 Python 虚拟环境中。

### 坑 2：绝对不能简单把 `timeout` 设为 `None`（永不超时）
- `InstallationService` 执行期间持有全局互斥锁 `_install_lock`（阻塞引擎重启、向量重建、平台升级、新安装提交）。
- 若完全取消超时，遇到 TCP 半开连接或代理僵死会导致任务永久卡在 `running`，平台锁死。
- **并且要注意一个隐蔽细节**：pip 打印 `Installing collected packages: ...` 后，在解压写入 150+ 个包（尤其是 Windows 开启实时查杀或慢盘时）期间 **stdout 可能数分钟没有任何新行输出**！
- **正确做法**：维护一个共享的 `last_activity = loop.time()` 单调时钟：
  - 每次 `process.stdout.read(8192)` 收到非空字节时刷新 `last_activity`；
  - `_observe_writes` 每次检测到新写入 `.dist-info/RECORD`（`count > last`）时**同样刷新 `last_activity`**；
  - 仅当 `now - last_activity >= idle_timeout`（默认 **300 秒**）才判定卡死并中止进程。

### 坑 3：启动自动同步（策略 B）绝不能污染既有 `TestClient(app)` 测试，也不能违反 ADR-0002
- 仓库内有多个测试（如 `tests/test_app.py`、`tests/test_shared_engine.py`、`tests/test_engine_isolation.py`、`tests/test_frontend.py`）直接 `from memora.app import app` 并用 `TestClient(app)` 启动 lifespan，且数据目录是空的临时目录。如果 `lifespan` 无条件触发后台同步，这些测试会立即在后台拉起 `venv/pip`，造成 `409 InstallationBusy`、文件竞争和离线测试失败。
- 同时 `tests/test_architecture.py` 的 `test_configuration_does_not_export_secrets` **AST 禁止 `cli.py` 修改 `os.environ`**。
- **正确做法**：
  - 在 `backend/memora/app.py`（或 `application/installations.py`）维护一个纯 Python 模块级默认开关 `_AUTO_SYNC_DEFAULT = False` 和 `set_auto_sync_default(enabled: bool) -> None`；
  - `backend/memora/cli.py` 在真实启动 uvicorn 服务（`uvicorn.run("memora.app:app", ...)`）之前调用 `set_auto_sync_default(True)`（不写 `os.environ`！）；
  - `should_auto_sync_engine()` 解析顺序：
    1. 若环境变量 `MEMORA_AUTO_SYNC_ENGINE`（经 `environment.get("AUTO_SYNC_ENGINE")` 读取，兼容 `BMP_`）显式为 `"1"`/`"true"`/`"yes"` → 返回 `True`；
    2. 若显式为 `"0"`/`"false"`/`"no"` → 返回 `False`；
    3. 未设置时返回 `_AUTO_SYNC_DEFAULT`（真实 `memora` CLI / Docker 启动为 `True`，直接导入 `app` 的离线测试为 `False`）。
- **同时严守 ADR-0002 的非重放约束**：`ensure_pinned_engine()` 仅在满足以下全部条件时才自动启动后台同步：
  1. `should_auto_sync_engine()` 为 `True`；
  2. 当前活动环境不是 `invalid_pointer`（指针损坏必须人工介入，不能偷偷覆盖），且 `current_version != PINNED_ENGINE_VERSION`；
  3. 当前没有运行中的任务且不处于 `maintenance_blocked` / `switch_maintenance_active()`；
  4. `self.current`（持久化的 `installation.json`）**不是** `interrupted`（重启不自动重放中断任务！），且**不是**针对同一个 `target == PINNED_ENGINE_VERSION` 已经处于 `failed` / `rolled_back` / `cancelled`（防止断网时每次重启死循环刷任务）。

### 坑 4：受管路径拼接与 AST 架构守卫
- `tests/test_architecture.py` 强制要求所有受管路径段只能由 `backend/memora/infrastructure/project_storage.py` 构造；`api/` 层对引擎底层模块零豁免。
- 新增的 `<DATA_ROOT>/pip-cache` 目录路径必须封装在 `project_storage.py` 的 `RuntimeEnvironments` 上（如 `pip_cache_dir` 属性与 `ensure_pip_cache_dir()`），不得在其他文件直接拼路径。
- 校验 Docker 内置目录 `MEMORA_BUNDLED_ENGINE_DIR` 时，必须检查：绝对路径、存在且为目录、目录本身与 `bin`/`Scripts` 目录均非符号链接/联接点、`python` 为文件、不在 `data_root/users` 下，且读取到的 `environment_version` 合法。

### 坑 5：Docker 升级与 ADR-0011 后台原地升级的交互边界
必须正确处理 5 种真实部署组合（下文 P0 给出精确解析表）：
1. **全新 Docker 启动**：空卷 + 镜像内置 `1.1.0 == PINNED` → 直接使用内置环境，0 下载 0 等待。
2. **Docker 镜像升级（已有旧版数据卷）**：旧卷里 `engine-runtime.json` 或 `basic-memory-runtime` 是 `1.1.0`，新镜像内置 `1.2.0 == PINNED` → 不静默绕过恢复点，而是由同步任务把 `bundled` 作为**免下载候选源**走完备份恢复点 → 停旧进程 → 切换指针（`source="bundled"`）→ 业务复验 → 失败自动回滚到旧版 `1.1.0`！
3. **旧 Docker 容器内走 ADR-0011 后台原地升级 Memora wheel**：镜像内置仍是 `1.1.0`，新 wheel 锁定 `1.2.0` → 识别到 `bundled (1.1.0) != PINNED (1.2.0)`，回落到受管安装流程在数据卷 `basic-memory-environments/<uuid>` 安装 `1.2.0`。
4. **Windows/Linux 本机全新启动**：无内置目录 → 启动后自动后台安装 `1.1.0` 到 `basic-memory-environments/<uuid>` 并写指针；笔记/图谱立即可用，概览页实时看进度。
5. **Windows/Linux 本机 Memora 升级（旧版 `1.1.0` → 新锁定 `1.2.0`）**：启动后自动后台安装 `1.2.0`，走恢复点 + 切换 + 复验 + 失败回滚。

### 坑 6：前端隐藏「引擎管理」页时必须同步清理全部 10 处引用
已通过 `git grep` 核实当前全部关联落点，缺一不可：
1. `backend/memora/app.py`：`@app.get("/initialize")` 重定向从 `"/admin/engine"` 改为 `"/admin"`；
2. `frontend/src/Initialize.vue`：初始化完成跳转从 `"/admin/engine"` 改为 `"/admin"`，提示文案从「请在「引擎管理」安装」改为「登录后系统会自动准备 Basic Memory 引擎，可在「平台概览」查看进度」；
3. `frontend/src/Login.vue`：`area === "engine"` 统一跳 `"/admin"`；
4. `frontend/src/navigation.ts`：`/admin/engine` 改为 `{ path: "engine", redirect: "/admin" }`（保留旧书签平滑跳转不 404）；
5. `frontend/src/router.ts`：移除对 `to.name === "versions"` 的特殊分支，未启用共享引擎访问 `engineSettings` 时回退到 `{ name: "admin" }`；
6. `frontend/src/admin/AdminLayout.vue`：移除侧边栏 `<Boxes />引擎管理` 菜单项；
7. `frontend/src/admin/Platform.vue`：移除 `引擎管理 →` 链接，把引擎就绪状态、失败/待同步重试按钮、取消按钮、维护阻断告警与 `<InstallProgress />` 合入 Basic Memory 卡片；
8. `frontend/src/Settings.vue`：共享模式修改向量模型保存后，跳转目标从 `"versions"` 改为 `"engineSettings"`，并在共享引擎设置页挂载 `<SharedMaintenance v-if="shared && user?.is_admin" />`（保证重启共享引擎与重建向量索引入口不丢失）；
9. `frontend/src/installation.ts`：轮询触发页面从 `page.value === "versions"` 改为 `page.value === "admin"`；toast 文案「请查看后台引擎管理」改为「请查看平台概览」；新增取消任务调用与锁定版同步提交；
10. `frontend/src/engineStatus.ts` 与 `frontend/src/InstallProgress.vue`：补充 `bundled` / `version_locked` / `cancelled` / `idle_timeout` 状态与错误文案，修正 `timeout` 提示文案。

---

## 3. 分阶段实施明细（P0 → P5）

### P0：锁定版本单一真相源、内置环境解析与指针兼容

**涉及文件**：
- `backend/memora/infrastructure/project_storage.py`
- `backend/memora/infrastructure/runtime/environments.py`
- `backend/memora/infrastructure/runtime/packages.py`（导出常量）

**设计要求**：
1. 在 `environments.py` 定义唯一锁定版本常量：
   ```python
   PINNED_ENGINE_VERSION = "1.1.0"
   ```
   并提供辅助函数 `pinned_engine_version() -> str`（返回 `PINNED_ENGINE_VERSION`）。
2. 在 `project_storage.py` 的 `RuntimeEnvironments` 新增：
   - `pip_cache_dir` 属性：`self.data_root / "pip-cache"`；
   - `ensure_pip_cache_dir() -> Path`：通过 `_ensure_directory(self.pip_cache_dir, self.data_root)` 创建并校验非符号链接。
3. 扩展 `environments.py` 以支持 Docker 内置环境（通过 `environment.get("BUNDLED_ENGINE_DIR")` 读取 `MEMORA_BUNDLED_ENGINE_DIR`）：
   - 新增 `BundledEnvironment`（或复用 `RuntimeSelection` 增加 `bundled: bool = False`）：
     - `bundled_environment(data_root: Path | None = None) -> RuntimeSelection | None`：
       - 未配置 `MEMORA_BUNDLED_ENGINE_DIR` 时返回 `None`；
       - 严格校验：必须为绝对路径、非符号链接/联接点、是目录、不位于 `data_root/users` 内、`bin`/`Scripts` 非符号链接、`python` 为文件、能读出有效 `environment_version(root)`；不满足则返回 `None`（不崩溃，且记一条 warning，不泄露敏感信息）。
   - 扩展 `RuntimePointer`（保持 `schema_version: Literal[1] = 1` 向后兼容已有 `engine-runtime.json`）：
     - 新增 `source: Literal["managed", "bundled"] = "managed"`；
     - `environment_id: str | None = None`；
     - 模型校验器：
       - 当 `source == "managed"` 时，`environment_id` 必填且为合法规范化 UUID（与现有行为完全一致）；
       - 当 `source == "bundled"` 时，`environment_id` 必须为 `None`。
     - 新增 `new_bundled_pointer(version: str) -> RuntimePointer`。
   - `read_pointer(data_root)` 与 `active_environment(data_root)` 精确解析规则：
     - **情况 1：`engine-runtime.json` 存在**：
       - 解析失败或非普通文件/是符号链接 → 抛 `RuntimeSelectionInvalid`（fail-closed）；
       - `source == "managed"` → 按原逻辑校验 `basic-memory-environments/<uuid>` 且 `environment_version == pointer.version`；
       - `source == "bundled"` → 校验 `bundled_environment(data_root)` 存在且 `bundled.version == pointer.version`；若镜像更新导致 bundled 版本已变或消失，抛 `RuntimeSelectionInvalid`？**注意**：这里要区分！如果 Docker 用户从内置 `1.1.0` 升级到内置 `1.2.0` 的新镜像，旧卷里的 `engine-runtime.json` 若写着 `source="bundled", version="1.1.0"`，而新容器里 `/opt/memora-engine` 已经是 `1.2.0`（且 `1.2.0 == PINNED_ENGINE_VERSION`），不能让新容器因为找不到旧的 `1.1.0` 而报 `invalid_pointer` 锁死！
       - **更稳妥的设计**：
         - `source == "bundled"` 时，若当前 `bundled_environment()` 存在且 `bundled.version == PINNED_ENGINE_VERSION` 且 `Version(bundled.version) >= Version(pointer.version)`，允许直接解析到当前 `bundled`（并在版本变化时交由启动同步/校验流程更新指针或做数据目录快照）；若 `bundled_environment()` 缺失（例如用户把数据卷从 Docker 迁到了无内置环境的宿主机），则视为环境缺失（`status="missing"`，可由本机自动安装 `PINNED_ENGINE_VERSION` 恢复！），而不是永久 `invalid_pointer`！
         - 仅当 `engine-runtime.json` JSON 损坏、字段非法、符号链接或 `source == "managed"` 指向的环境缺失/版本不匹配时，才抛 `RuntimeSelectionInvalid`。
     - **情况 2：`engine-runtime.json` 不存在**：
       - 若 legacy `data_root / "basic-memory-runtime"` 的 `python` 存在（旧版存量部署）：优先返回 `legacy=True`（让既有版本继续服务，并由启动自动同步按需平滑升级到 `PINNED_ENGINE_VERSION`）；
       - 否则，若 `bundled_environment(data_root)` 存在且 `bundled.version == PINNED_ENGINE_VERSION`：直接返回该 `bundled` 选择（`bundled=True, legacy=False`）；
       - 否则返回 `legacy`（`python` 不存在，即 `status="missing"`）。
   - `environment_status(data_root)` 补充返回字段（保留所有既有字段）：
     - `status` 新增 `"bundled"`（当 `selection.bundled` 为真）；
     - `bundled: bool`；
     - `pinned_version: str`（等于 `PINNED_ENGINE_VERSION`）；
     - `sync_required: bool`（当状态不是 `invalid_pointer` 且 `version != PINNED_ENGINE_VERSION` 时为 `True`）。

**P0 验收测试**：
- 单元测试覆盖 `RuntimePointer` 新旧 JSON 兼容、非法组合拒绝、`bundled_environment` 路径/符号链接拒绝、5 种解析优先级场景、`environment_status` 新增字段。

---

### P1：重构 `packages.py` 与任务取消机制（空闲超时 + 持久化缓存 + 镜像/代理）

**涉及文件**：
- `backend/memora/infrastructure/runtime/packages.py`
- `backend/memora/application/installations.py`
- `backend/memora/api/admin.py`

**设计要求**：
1. **空闲无输出超时替代 900 秒总时长硬超时**（`packages.py`）：
   - 新增可配置常量（通过 `environment.get(...)` 读取）：
     - `DEFAULT_INSTALL_IDLE_TIMEOUT = 300`（`MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT`，单位秒，最低下限 30；用于检测真卡死）；
     - `DEFAULT_INSTALL_MAX_TIMEOUT = 7200`（`MEMORA_ENGINE_INSTALL_TIMEOUT`，单位秒，2 小时安全兜底；设为 `0` 表示仅受空闲超时约束，不限制总时长）；
     - `VENV_CREATE_TIMEOUT = 180`（建空 venv 超时）。
   - 在 `_run(command, progress, *, idle_timeout: int, max_timeout: int | None = None, env_overrides: dict[str, str] | None = None)` 中：
     - 维护 `last_activity = loop.time()`；
     - `_observe_writes` 接收一个回调 `touch()`，每当 `count > last`（检测到新的 `.dist-info/RECORD` 落盘）时调用 `touch()` 刷新 `last_activity`；
     - 主读取循环每次用 `await asyncio.wait_for(process.stdout.read(8192), timeout=min(15.0, remaining_idle, remaining_total))` 分片等待：
       - 若读到非空 `chunk`，刷新 `last_activity`；
       - 若 `asyncio.TimeoutError`（本次 15s 窗口无新输出），检查：
         - 是否超过 `max_timeout` → 抛出 `InstallError("timeout")`；
         - 是否 `loop.time() - last_activity >= idle_timeout` → 抛出 `InstallError("idle_timeout")`；
         - 否则继续等待（支持中途收到 `asyncio.CancelledError` 立即中断并杀掉子进程！）。
     - `finally` 中保证取消 `observer` 并终止/回收子进程（Windows/Linux 均确保 `process.kill()` + `await process.wait()`）。
2. **`pip install` 参数与环境增强**（`packages.py`）：
   - `install_candidate` 与 `install_package` 调用 pip 时增加：`"--timeout", "60", "--retries", "5"`；
   - 构造子进程 `env`（不修改当前进程 `os.environ`）：
     - 默认注入 `PIP_CACHE_DIR` 为 `str(layout.ensure_pip_cache_dir())`（若 `os.environ` 未显式设置 `PIP_CACHE_DIR`）；
     - 若 `environment.get("ENGINE_PIP_INDEX_URL")` 已设置且 `os.environ` 未设置 `PIP_INDEX_URL`，注入 `PIP_INDEX_URL`；
     - 若 `environment.get("UPDATE_PROXY")` 已设置且 `os.environ` 未设置 `HTTPS_PROXY`/`https_proxy`/`HTTP_PROXY`/`http_proxy`，将代理同时注入 `HTTPS_PROXY` 和 `HTTP_PROXY`（方便已配平台更新代理的用户开箱复用；绝不写入日志或事件）。
3. **支持候选安装阶段主动取消**（`installations.py` + `api/admin.py`）：
   - `Installation.status` 允许 `"cancelled"`（或用 `"failed"` + `error="cancelled"`——**推荐保留现有 status 枚举不动或谨慎扩展**；为了最小化对既有前端/契约和 `test_engine_switch.py` 的冲击，直接沿用 `status="failed"` + `error="cancelled"` + `failed_stage=job.stage`，或增加 `"cancelled"` 后同步更新 `contracts.ts` 和 `engineStatus.ts`。本方案推荐：**沿用 `status="failed"` + `error="cancelled"`**，前端与后端契约零破坏，语义清晰且可立即重试！）。
   - `InstallationService.cancel() -> Installation`：
     - 加 `self._lock` 检查：
       - 若当前没有运行中的任务 → 抛 `InstallationNotCancellable("no_running_job")`（路由返回 409）；
       - 若 `self.current.stage != "candidate_install"` 或 `self.current.maintenance` 或 `self.current.pointer_switched` → 拒绝取消（已进入备份/切换窗口不可中途取消，路由返回 409）；
       - 标记内部 `_cancel_requested_job_id = self.current.id` 并调用 `self._task.cancel()`，等待任务收尾清理候选目录与锁；
       - 在 `_run()` 的 `except asyncio.CancelledError:` 中区分：若是主动取消（`job.id == self._cancel_requested_job_id`），写为 `status="failed"`, `error="cancelled"`, `failed_stage="candidate_install"`, 清理未激活候选环境，释放锁，**不重新抛出 `CancelledError` 导致任务未消费异常**；若是服务端 shutdown 导致的取消，保持原有 `status="interrupted"` 行为并 `raise`！
   - 新增管理员接口：`POST /api/installation/cancel`（仅管理员 401/403，不可取消返回 409，成功返回 200 及更新后的 `Installation` 对象，响应带 `Cache-Control: no-store`）。

**P1 验收测试**：
- 单元测试（mock 子进程，不连外网）：
  - 模拟持续缓慢输出（总时长 > `idle_timeout` 但每次间隔 < `idle_timeout`）→ **不超时，正常成功**；
  - 模拟输出停滞但 `_written()` 持续写入新包 → **不超时，正常成功**；
  - 模拟完全无输出也不写盘超过 `idle_timeout` → **触发 `idle_timeout` 并清理候选目录、杀子进程**；
  - 验证 `PIP_CACHE_DIR` 默认落到 `<DATA_ROOT>/pip-cache`、`MEMORA_ENGINE_PIP_INDEX_URL` 和 `MEMORA_UPDATE_PROXY` 正确透传且不覆盖显式 `PIP_INDEX_URL`/`HTTPS_PROXY`；
  - 验证候选安装阶段 `POST /api/installation/cancel` 成功取消、清理候选目录、释放锁且可重新提交；
  - 验证进入 `backup_verification`/`switch` 阶段后 `POST /api/installation/cancel` 返回 409；
  - 验证非管理员返回 403、未登录返回 401。

---

### P2：锁定版本同步策略、裁剪用户机在线预检与启动自动同步（策略 B）

**涉及文件**：
- `backend/memora/application/engine_switch.py`
- `backend/memora/application/installations.py`
- `backend/memora/api/admin.py`
- `backend/memora/app.py`
- `backend/memora/cli.py`

**设计要求**：
1. **服务端强制锁定版本**（`api/admin.py` + `engine_switch.py`）：
   - `POST /api/installation/{action}`：
     - `version` 参数改为可选；若调用方显式传了 `version` 且 `version != PINNED_ENGINE_VERSION`，直接返回 **422**（`detail="引擎版本由平台锁定，仅支持同步当前受支持版本。"`）；
     - 若未传 `version`，自动解析为 `PINNED_ENGINE_VERSION`；
     - `action` 仍接受 `"install"` / `"upgrade"` 保持接口向后兼容，内部按当前是否已有已安装引擎决定首次安装还是跨版本升级路径。
   - `GET /api/installation` 与 `GET /api/installation/local`：
     - 业务接口不再访问外网 PyPI（`installation_status` 当锁定模式启用或 `local_only=True` 时，返回 `latest_version=PINNED_ENGINE_VERSION`、`versions=[PINNED_ENGINE_VERSION]`、`update_available=bool(current and current != PINNED_ENGINE_VERSION)`，响应毫秒级且离线可用）；
     - 注意：`packages.releases()` 函数保留不动（`tests/test_installations.py` 中对 `releases()` 或 `installation_status` 的测试若依赖旧行为，在 P5 中明确区分并保留对 `releases()` 的直接单测，同时更新接口契约测试）。
   - `GET /api/admin/engine/status` 与 `GET /api/admin/overview`：
     - 在既有响应结构上**增量添加**（不删改已有字段）：
       - `pinned_version: str`
       - `sync_required: bool`
       - `auto_sync_enabled: bool`（在 `/api/admin/engine/status`）
     - `/api/admin/overview` 的 `basic_memory` 对象中同步包含 `pinned_version` 和 `sync_required`（让 `Platform.vue` 一次请求即可渲染完整状态）。
2. **裁剪用户机在线重型预检 + 支持 Docker Bundled 免下载切换**（`engine_switch.py`）：
   - `execute_switch(...)` 新增关键字参数 `run_preflight: bool = False`（默认关闭用户机在线重型沙箱预检；显式传 `run_preflight=True` 时完整执行原有 `EnginePreflightService` 流程，供 CI/发版前验收及既有 `test_engine_switch.py` 回归测试使用）：
     - **候选准备阶段（`candidate_install`）**：
       - 检查 `bundled_environment(root)`：若存在且 `bundled.version == target`，**直接复用内置环境，跳过 `venv` 与 `pip install`**（`using_bundled = True`）；
       - 否则执行 `install_candidate_for_switch(root, version=target, progress=progress)`（走 P1 的空闲超时 + `pip-cache`）；
     - **轻量验证**：
       - 当 `run_preflight=False` 时，跳过 `EnginePreflightService` 沙箱，改为快速子进程导入验证：`[str(candidate_python), "-c", "import basic_memory"]`（30 秒超时，校验解释器与包真实可导入），阶段记为 `capability_verification`；
       - 当 `run_preflight=True` 时，走原有完整 `EnginePreflightService`；
     - **首次安装 vs 跨版本升级区分**：
       - **首次安装**（`source_selection` 无有效旧解释器，即 `job.previous_version is None`）：
         - 若无需迁移既有引擎库（无任何已有引擎数据库），可安全跳过恢复点创建（或走轻量空恢复点），直接写入指针（managed 或 bundled）→ 若已有工作区则执行 `business_verification` → `completed`；
       - **跨版本升级**（`job.previous_version is not None`）：
         - **完整保留 C2 保护机制**：`backup_verification`（创建并核验恢复点）→ `stop_old_process` → `switch`（原子替换 `engine-runtime.json`，若 `using_bundled` 则写 `new_bundled_pointer(target)`）→ `business_verification` → 失败自动回滚恢复旧指针、旧数据库与配置！
         - 特别注意：若旧版环境是 `legacy` 或 `managed`，且本次切换为 `bundled`，回滚时需按恢复点恢复旧指针（`source="managed"` 或删除指针回到 `legacy`）并验证旧版可用；`engine_recovery.py` 需确保处理 `source.bundled` 字段不报错。
3. **启动自动后台同步（策略 B）**（`installations.py` + `app.py` + `cli.py`）：
   - 在 `app.py` 提供 `set_auto_sync_default(enabled: bool)` 与 `should_auto_sync_engine() -> bool`（见坑 3 规则）；
   - `cli.py` 在 `uvicorn.run("memora.app:app", ...)` 前调用 `set_auto_sync_default(True)`；
   - `InstallationService` 新增 `async def ensure_pinned_engine(self) -> Installation | None`：
     - 检查全部前置条件（见坑 3 的 4 条守卫）：
       1. 若环境状态为 `invalid_pointer` → 记 warning 并返回 `None`；
       2. 若当前活动版本已等于 `PINNED_ENGINE_VERSION` → 返回 `None`；
       3. 若已有 running 任务或 `maintenance_blocked` 或 `switch_maintenance_active()` → 返回 `None`；
       4. 若 `self.current` 为 `interrupted`，或 `self.current.target == PINNED_ENGINE_VERSION` 且状态为 `failed` / `rolled_back` → 返回 `None`（不自动重放，等待管理员在「平台概览」点重试）；
       5. 否则按 `action = "upgrade" if current_version else "install"`、`target = PINNED_ENGINE_VERSION`、`idempotency_key = f"auto-sync:{PINNED_ENGINE_VERSION}"` 提交后台任务并返回任务对象。
   - `app.py` lifespan 中，在 `await installs.recover()` 和 `application.state.installations = installs` 之后：
     ```python
     if should_auto_sync_engine():
         try:
             await installs.ensure_pinned_engine()
         except (InstallationBusy, OSError) as error:
             logger.warning("启动自动同步引擎跳过：%s", type(error).__name__)
     ```
     （注意：只启动后台 task，绝不 `await self._task`，不阻塞应用对外提供服务。）

**P2 验收测试**：
- 单元测试覆盖：
  - `POST /api/installation/install?version=0.9.0`（非锁定版本）返回 422；
  - `POST /api/installation/install`（不传版本）默认同步 `PINNED_ENGINE_VERSION`；
  - `ensure_pinned_engine()` 完整状态矩阵：
    - 全新未安装 + 开启自动同步 → 自动启动 `install`；
    - 旧版 `1.0.0` + 锁定 `1.1.0` → 自动启动 `upgrade`；
    - 已有 `bundled` `1.1.0` → 不启动任务；
    - 上次任务 `interrupted` → **绝不自动启动**（ADR-0002）；
    - 上次任务同版本 `failed` / `rolled_back` → **绝不自动启动**；
    - 上次任务是旧版本 `1.0.0` 的 `failed`，现平台升级锁定 `1.1.0` → 允许自动启动同步 `1.1.0`；
    - `invalid_pointer` 或 `maintenance_blocked` → 不启动；
    - 既有 `TestClient(app)` 离线测试在不设 `MEMORA_AUTO_SYNC_ENGINE=1` 时不自动启动。
  - `execute_switch`：首次安装（`run_preflight=False`）不调用 `EnginePreflightService`；跨版本升级保留恢复点与失败回滚；`run_preflight=True` 仍完整执行预检。

---

### P3：Docker 镜像预装锁定版 BM 引擎与部署配置更新

**涉及文件**：
- `Dockerfile`
- `compose.yaml`
- `.env.example`

**设计要求**：
1. 更新 `Dockerfile`（Python 3.12 运行阶段）：
   - 声明 `ARG BASIC_MEMORY_VERSION=1.1.0` 和 `ARG PIP_INDEX_URL=""`；
   - 在 `USER platform` 之前以 `root` 身份创建只读独立引擎环境：
     ```dockerfile
     ARG BASIC_MEMORY_VERSION=1.1.0
     ARG PIP_INDEX_URL=""
     ENV MEMORA_BUNDLED_ENGINE_DIR=/opt/memora-engine
     RUN python -m venv /opt/memora-engine \
         && if [ -n "$PIP_INDEX_URL" ]; then \
              /opt/memora-engine/bin/python -m pip install --no-cache-dir --timeout 60 --retries 5 -i "$PIP_INDEX_URL" "basic-memory==${BASIC_MEMORY_VERSION}"; \
            else \
              /opt/memora-engine/bin/python -m pip install --no-cache-dir --timeout 60 --retries 5 "basic-memory==${BASIC_MEMORY_VERSION}"; \
            fi \
         && /opt/memora-engine/bin/python -c "import basic_memory"
     ```
   - 确保 `/opt/memora-engine` 属主为 `root:root`、权限 `a+rX`（`platform` 用户只读可执行，无法篡改内置环境）。
2. 更新 `compose.yaml`：
   - 可选透传环境变量（留空时不影响默认行为）：
     - `MEMORA_AUTO_SYNC_ENGINE: ${MEMORA_AUTO_SYNC_ENGINE:-}`
     - `PIP_INDEX_URL: ${PIP_INDEX_URL:-}`
     - `HTTPS_PROXY: ${HTTPS_PROXY:-}`
     - `HTTP_PROXY: ${HTTP_PROXY:-}`
3. 更新 `.env.example`：
   - 补充 `MEMORA_AUTO_SYNC_ENGINE`、`MEMORA_ENGINE_PIP_INDEX_URL` / `PIP_INDEX_URL`、`MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT` 的简明中文注释。
4. 新增一致性单测（放在 `tests/test_installations.py` 或 `tests/test_architecture.py`）：
   - 解析仓库根目录 `Dockerfile` 中的 `ARG BASIC_MEMORY_VERSION=...`，断言它**严格等于** `environments.PINNED_ENGINE_VERSION`（防止以后升级 BM 版本时只改一处漏改另一处）。

---

### P4：前端隐藏「引擎管理」页面并收口到「平台概览」与「共享引擎设置」

**涉及文件**：
- `frontend/src/admin/AdminLayout.vue`
- `frontend/src/navigation.ts`
- `frontend/src/router.ts`
- `frontend/src/Login.vue`
- `frontend/src/Initialize.vue`
- `frontend/src/Settings.vue`
- `frontend/src/admin/Platform.vue`
- `frontend/src/installation.ts`
- `frontend/src/engineStatus.ts`
- `frontend/src/InstallProgress.vue`
- `frontend/src/api/client.ts` & `frontend/src/api/contracts.ts`

**设计要求**：
1. **隐藏引擎管理导航与路由收敛**：
   - `AdminLayout.vue`：删除「引擎管理」侧边栏按钮；
   - `navigation.ts`：`/admin/engine` 改为重定向 `{ path: "engine", redirect: "/admin" }`；`Page` 类型中若不再使用 `"versions"` 则同步清理（并核对全仓无残留引用）；
   - `router.ts`、`Login.vue`、`Initialize.vue`：所有原指向 `/admin/engine` 或 `versions` 的逻辑统一指向 `/admin`（`admin`）；
   - `frontend/src/admin/Engine.vue`：不再挂载到路由；若保留该文件需确认 `pnpm check`（ESLint + `vue-tsc`）无报错，否则可直接移除前端页面组件（底层后端预检与切换模块完整保留供 CI 使用）。
2. **共享引擎维护迁移到「共享引擎设置」**：
   - 在 `frontend/src/Settings.vue` 中，当 `shared && user?.is_admin` 时渲染 `<SharedMaintenance />`（放在设置页顶部或底部清晰分区）；
   - 共享模式保存向量模型配置触发重建后，跳转目标从 `"versions"` 改为 `"engineSettings"`（停留在共享引擎设置页即可直接看到 `SharedMaintenance` 的重建任务进度）。
3. **「平台概览」（`Platform.vue`）承接锁定版引擎状态与失败重试**：
   - 移除 `引擎管理 →` 按钮；
   - Basic Memory 卡片展示：
     - 当前版本（已安装版本号或“未安装”）；
     - 平台锁定版本（仅当 `sync_required` 或未安装时提示“需同步至 `pinned_version`”）；
     - 环境来源标签（如“内置引擎” / “受管环境” / “兼容环境”）；
     - 若存在 `selection_error` / `environment.warning` / `maintenance`，显示醒目告警条；
     - **正常就绪态**（已安装且等于 `pinned_version`，且无运行中/异常任务）：**完全只读，不显示任何安装/升级/选版本按钮**；
     - **待同步 / 失败 / 中断 / 回滚态**：显示单一按钮「立即同步引擎」或「重试同步」（点击调用 `submitSync()`，不传版本号、只同步平台锁定版本，带幂等键与防重复提交）；
     - **运行中态**：展示 `<InstallProgress />`，并在 `stage === "candidate_install"` 且 `!maintenance` 时显示「取消」按钮（点击二次确认后调用 `POST /api/installation/cancel`）。
   - 任务状态从 `running` 变为终态（`succeeded` / `rolled_back` / `failed`）时，自动刷新 `admin/overview` 概览数据，确保版本号即时更新。
4. **前端轮询与文案修复**：
   - `installation.ts`：将 `page.value === "versions"` 改为 `page.value === "admin"`；登录为管理员时依然自动 `poll()` 一次（如果本机启动正在后台自动安装，管理员一进后台就能立刻看到实时进度条）；切换账号/退出登录时照旧停止并清空状态；
   - `engineStatus.ts`：
     - `environmentStatusLabel` 新增 `bundled -> "内置引擎已就绪"`；
     - `failureLabels` 新增：
       - `idle_timeout: "下载或安装长时间无进展已自动中止，请检查网络或配置 PyPI 镜像源后重试。"`
       - `cancelled: "安装任务已手动取消，可随时重新提交。"`
       - `version_locked: "引擎版本由当前平台版本锁定，不支持手动切换到其他版本。"`
       - 更新 `timeout: "安装总耗时超出上限，请检查网络或配置 PyPI 镜像源后重试。"`
   - `api/client.ts`：补充 `installationCancelUrl = "installation/cancel"`；`installationSubmitUrl` 支持不传 `version` 参数。

---

### P5：测试补齐、文档与 ADR 更新、全量门禁验收

**必须更新的文档**：
1. 新增 `docs/decisions/0017-pinned-engine-delivery.md`：记录平台锁定单一 BM 版本、Docker 镜像内置独立 venv、本机启动自动同步守卫（与 ADR-0002 非重放约束的关系）、空闲无输出超时与持久化 `pip-cache` 的架构决策。
2. 更新 `docs/decisions/0002-installation-jobs.md`：同步反映锁定版本、取消接口与空闲超时策略。
3. 更新 `docs/功能文档/architecture.md` 与 `README.md`：说明 Docker 镜像内置引擎、Windows/Linux 本机自动同步与国内镜像/代理环境变量配置方法。

**必须验证的测试清单（严禁删减核心断言）**：
1. 后端定向回归：
   - `python -m unittest tests.test_installations tests.test_engine_switch tests.test_engine_preflight tests.test_app tests.test_shared_engine tests.test_frontend tests.test_architecture`
2. 前端定向回归：
   - 更新 `frontend/tests/navigation.test.ts`（`/admin/engine` 重定向 `/admin`、侧边栏无「引擎管理」）；
   - 更新 `frontend/tests/installation.test.ts`（新增取消任务、锁定版本提交、在 `admin` 页轮询、账号切换清空）；
   - 更新 `frontend/tests/engine.test.ts`（适配 `Platform.vue` 引擎卡片就绪只读态、自动同步进度、失败重试、取消、`SharedMaintenance` 在共享设置页展示）。
3. 仓库全量门禁（最终必跑）：
   - `python scripts/check.py`
4. 明确标注未验证项（若当前环境未执行）：
   - 真实 `docker build` + 容器启动验证（`/opt/memora-engine` 命中零下载启动）；
   - 真实 PyPI / 国内镜像源的 Windows 与 Linux 本机全量安装与空闲超时实测；
   - 真实跨版本 BM 升级与回滚 opt-in 演练（`tests/test_live_engine_upgrade.py`）。

---

## 4. 逐阶段交接记录模板（执行模型每步填写）

每完成一个阶段（P0 / P1 / P2 / P3 / P4 / P5）后，按如下格式汇报并附在本节或回复中：

```markdown
### 阶段 Px 交接记录
- 基线提交：<git rev-parse --short HEAD>
- 改动文件：<逐个列出>
- 已执行验证命令与结果：
  - 通过：<命令与用例数>
  - 跳过：<明确原因>
  - 失败：<无 / 具体项>
  - 未验证：<真实 Docker 构建 / 真实 PyPI 安装等>
- 关键不变量自检：
  - [ ] 未向 pyproject.toml 引入 basic-memory
  - [ ] cli.py / settings.py / deployment.py 未修改 os.environ
  - [ ] 离线 TestClient 测试未触发真实 pip 安装
  - [ ] 底层预检模块及测试保留完整
  - [ ] 未新增/修改 Alembic 迁移
- 下一阶段入口与遗留风险：<说明>
```
