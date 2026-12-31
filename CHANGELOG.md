# 版本记录（Changelog）

本文件记录 Memora 每个公开发布版本的新增、变更与修复内容。
版本号遵循 `语义化版本`，发布日期为对应 GitHub Release 的发布时间。
更细的技术背景见 [`docs/decisions/`](docs/decisions/) 下的架构决策记录（ADR）。

对比链接：

- `v0.0.3` → `v0.0.4`：[compare/v0.0.3...v0.0.4](https://github.com/Sustainedg/Memora/compare/v0.0.3...v0.0.4)
- `v0.0.2` → `v0.0.3`：[compare/v0.0.2...v0.0.3](https://github.com/Sustainedg/Memora/compare/v0.0.2...v0.0.3)
- `v0.0.1` → `v0.0.2`：[compare/v0.0.1...v0.0.2](https://github.com/Sustainedg/Memora/compare/v0.0.1...v0.0.2)

---

## [0.0.4] - 2026-12-31

本次版本将 Basic Memory 引擎从「后台可选安装」改为「随平台版本锁定交付」，Web 管理后台对引擎完全只读，
同步与恢复由部署进程启动时决策；同时完成知识引擎防腐层（E0–E4）与项目服务职责拆分，优化目录清单遍历，
并加强登记读回与启动复验。本版本仅发布平台 wheel（无桌面端）。
升级方式：管理后台 → 平台升级 → 检查更新 → 升级；引擎同步由真实 CLI 启动时自动执行，失败后由部署人员
通过一次性启动参数 `MEMORA_ENGINE_RETRY_JOB_ID` 受控重试（见 [ADR-0018](docs/decisions/0018-deployment-owned-engine-sync.md)）。

### 新增

- **锁定版 Basic Memory 引擎交付与 Docker 内置引擎（ADR-0017）**：唯一锁定版本
  `PINNED_ENGINE_VERSION`（`1.1.0`），与 `Dockerfile` 的 `BASIC_MEMORY_VERSION` 由一致性单测强制相同；
  Docker 镜像内置只读 `/opt/memora-engine`（`MEMORA_BUNDLED_ENGINE_DIR`），`RuntimePointer` 增加
  `source: "managed" | "bundled"` 并保持 `schema_version=1` 向后兼容。安装超时改为空闲无输出感知
  （默认 300 秒，stdout 或包落盘刷新进展；总时长兜底 7200 秒），新增 `<DATA_ROOT>/pip-cache` 持久缓存、
  pip 重试与镜像 / 代理环境变量支持。
- **知识引擎防腐层（ADR-0015，E0–E4）**：`domain/engine.py` 定义纯领域值对象与统一错误层次，
  `application/ports/engine.py` 定义分面端口；`infrastructure/engines/basic_memory/` 集中全部 Basic Memory
  适配，`dialect.py` 吸收上游协议与数据库 schema 差异；`FakeEngine` 与通用契约测试支撑离线验收。
  检索仅接收已授权项目集合并二次校验每条命中，编号或绑定不一致即拒绝整次请求；向量统计不可读时报告
  「未知」而非 `0`。不新增数据库迁移，不破坏既有目录布局与 REST / MCP 契约。
- **Memora 品牌资源与文档整理**：新增记忆之树 / 知识图谱主图标、字标、多尺寸 PNG 与 favicon，接入登录、
  初始化、工作区侧栏、管理后台与 README；文档目录重组为 `功能文档` / `任务计划` / `decisions`，移除旧前端
  设计演示站，并同步更新架构说明、ADR-0015~0018 与 README 版本记录。
- **隔离的项目证据基准工具**：新增 `scripts/benchmark_project_evidence.py` 与配套测试，提供 R4a.1
  项目证据基线测量（不触碰用户数据）。

### 变更

- **后台引擎只读化与部署进程拥有同步 / 恢复（ADR-0018，S0–S3）**：旧写接口
  `POST /api/installation/{install|upgrade|cancel}` 退役并返回 `410 Gone`（未登录 `401`、普通成员 `403`），
  移除动态动作分发与向活动环境原地 `pip install` 的旧路径；唯一写入链为
  `cli.py → app.py:lifespan → InstallationService.recover / ensure_pinned_engine → execute_switch`。
  真实 CLI 默认在启动时自动同步锁定版本（`MEMORA_AUTO_SYNC_ENGINE` 可覆盖），离线 `TestClient` 默认关闭；
  `recover()` 先于新任务决策处理损坏快照与中断任务，失败后仅由部署人员以一次性启动参数
  `MEMORA_ENGINE_RETRY_JOB_ID` 重试。平台概览与共享引擎设置改为只读展示状态、任务 ID、进度、失败 / 维护
  原因与脱敏恢复提示；移除「引擎管理」侧边栏入口，`/admin/engine` 重定向 `/admin`。
- **项目服务职责拆分（R5a / R5c / R5d）**：收紧 `ProjectService` 引擎类型契约；归属证据逻辑抽离至
  `project_services/ownership.py`；登记发布与同步重试分别拆至 `publication.py` / `synchronization.py`，
  调用方不再访问私有发布方法；启动前按 `shared` / `workspace` 用途明确的公开方法分别发布并复验
  `engine_start_safe`。
- **目录清单遍历优化（R4b.1）**：`directory_manifest` 改用显式栈并在读取后复检，保持清单语义与并发安全。
- **外部同步导致项目目录缺失时的可用性（ADR-0016）**：目录缺失的请求返回 `409`，不替换项目、不返回部分
  检索结果、不自动重建目录；个人概览跳过不可读项目，管理概览返回 `unavailable_projects`，统计不完整时向量
  总量显示「未知」；生产 API、索引与嵌入检查子进程安装 Python 审计钩子，阻止 Basic Memory 自动新建用户
  同步根下的项目目录。

### 修复

- **登记读取失败与启动目录复验（R5d.1 / R5d.2）**：配置读取失败、结构损坏与非法登记条目不再被吞掉，
  发布前读取失败立即终止且零发布、不改配置字节与上游绑定；发布后读回失败或把普通文件误判为目录均拒绝
  启动；共享模式仅将受影响的协调发布 / 未决迁移工作区标记 `sync_pending`；`registered_path_keys` 对非法路径
  严格拒绝且错误信息不含路径文本。
- **引擎同步与恢复边界**：修复 PostgreSQL 首次建库证明与实际库名 / OID / 所有者 / 空库状态及受信配置一致
  性校验；损坏、超大或非法 UTF-8 建库日志不再导致启动失败；按指针归属（`unchanged` / `candidate` /
  `foreign`）处理在线与重启恢复冲突，外来指针不覆盖旧数据并进入维护阻断；同版 bundled 清理残留建库日志；
  SQLAlchemy URL 解析异常不再中断 lifespan。

### 验证与未验证范围

- **已验证**：完整离线质量门禁 `python scripts/check.py` 通过（前端 lint / format:check / Vitest 80 项 /
  build，Ruff check & format，后端 unittest 661 项、628 通过、33 跳过、0 失败）；Windows × SQLite ×
  真实 Basic Memory `1.1.0` 一次性 venv 下 `isolated` / `shared` 双模式启动、外部改名重新关联、共享与私有
  Agent 索引检索、在线移动与 `blocked` 隔离通过；真实 BM `1.0.0 → 1.1.0` 受控切换与失败回滚演练通过。
- **未验证 / 发布限制**：真实 Linux / macOS 实机、真实 Docker 镜像构建与旧容器卷切换、远端 GitHub Actions
  双平台 CI、可丢弃 PostgreSQL 集群实机复核、产品外网 PyPI 联网安装路径、真实浏览器手工回归，以及真实 BM
  双项目重新关联冷启动证据收敛耗时（`isolated` 引擎启动阶段异常、`shared` 嵌入索引 pending 与模型缓存未
  完成下载），继续按整改方案的未结范围跟踪，不作为已支持声明。

---

## [0.0.3] - 2026-12-25

本次版本为引擎安装与升级引入候选环境、兼容预检和受控切换：切换前先隔离验证候选版本并生成
可恢复点，切换后业务复验失败会自动回滚，无法完整恢复时进入维护阻断；同时补齐了真实
Basic Memory 1.0.0 → 1.1.0 的切换演练与 1.1.0 在线重新关联验收。
升级方式：管理后台 → 平台升级 → 检查更新 → 升级。

### 新增

- **候选环境与引擎解释器指针（C1）**：部署级指针 `engine-runtime.json` 成为引擎解释器的唯一来源；
  未设置指针时使用兼容环境 `basic-memory-runtime`，指针非法、指向缺失环境或版本不一致时拒绝
  启动引擎，不回退旧环境。候选版本安装到 `basic-memory-environments/<UUID>/` 的独立 venv 中，
  使用最终路径创建、不移动已创建的 venv，也不改动当前活动环境。
- **兼容预检与兼容记录（C1）**：候选安装与预检共用一次部署级互斥，互斥窗口覆盖整个预检，
  期间拒绝新的引擎启动、重启、索引维护和平台升级，已运行引擎的读写与本地笔记读写不受影响。
  预检在临时沙箱中进行：合成两个用户与五个项目（中文名、含空格名和 Agent 前缀目录），
  跨版本时由旧版本真实创建临时 SQLite 或 PostgreSQL 库及其副本，重写并核验所有绝对路径、
  配置、数据库连接和回环端口；候选进程不得写回原目录、原数据库或继承个人密钥。能力结果区分
  `passed` / `failed` / `not_applicable` / `unverified`，任一项 `failed` 或 `unverified` 都不记录为
  已验证；兼容记录写入部署级 `engine-compatibility.json`，按平台版本、BM 来源与目标版本、模式、
  数据库、操作系统和功能配置区分且不含绝对路径；新增管理员只读接口
  `GET /api/admin/engine/compatibility`。预检未通过（包括返回 `verified=false`）时删除候选环境，
  只有已验证的候选环境保留供后续切换使用。引擎进程环境变量改为显式白名单，主机未列出的变量与
  凭据不会传入引擎进程。
- **受控引擎切换、恢复点与自动回滚（C2）**：切换沿用管理员安装任务，阶段持久化为「候选安装 →
  能力验证 → 备份核验（生成可验证恢复点）→ 停旧进程 → 切换 → 业务复验 → 完成 / 自动恢复 /
  维护阻断」。切换只激活本次预检通过的确切 `CandidateEnvironment.environment_id`，并原子替换
  `engine-runtime.json`。切换前必须生成并核验部署级恢复点（旧指针/旧环境标识、引擎配置、
  SQLite 数据库快照、项目目录文件和平台项目映射）；缺少可验证恢复点（包括 PostgreSQL 暂不支持
  本地可验证数据库快照）时禁止有迁移风险的切换。切换后业务复验失败会停止新引擎，按恢复点同时
  恢复旧指针、旧解释器、配置、数据库、被改写文件和项目映射，并验证旧版可用；恢复不完整时保持
  维护阻断并输出不含绝对路径或密钥的恢复指引。
- **引擎管理界面**：引擎管理页展示运行版本、活动环境与指针损坏告警、候选版本、兼容预检记录
  及能力状态与原因、任务阶段、失败阶段、回滚/维护阻断状态与恢复指引；严格区分 PyPI 可安装
  列表与已验证列表，单版本或未实测组合标注「跨版本未验证」或「未验证」。提交带幂等键，
  加载/空列表/维护/轮询错误时禁用提交，断网只重连不改任务状态，切换账号或卸载后清空并丢弃迟到响应。
- **真实引擎验收与演练**：新增 Basic Memory 1.0.0 → 1.1.0 在 SQLite × macOS 下 isolated / shared
  的受控切换成功与失败回滚真实演练（旧/新引擎均为真实 BM 进程与真实 SQLite，业务复验失败与
  文件/配置/映射改写为故障注入）。同时补齐真实 BM 1.1.0 在线重新关联（isolated、shared、
  shared 后台恢复优先）与 blocked 隔离验收，并兼容 macOS 临时路径。

### 变更

- **安装与升级接口**：`POST /api/installation/install` / `upgrade` 支持 `Idempotency-Key`（或
  `idempotency_key` / `request_id` 查询参数），返回 202 与任务对象；同一幂等键重复提交返回原任务，
  安装、预检、索引维护、平台升级或维护阻断占用资源时返回 409。
  `GET /api/installation/job`、`GET /api/installation/local` 与新增
  `GET /api/admin/engine/status` 仅管理员可读，响应带 `Cache-Control: no-store`，轮询不启动
  引擎、不触发安装、不访问外网；`GET /api/installation` 仅管理员并按需拉取 PyPI 列表。
- **切换窗口与中断语义**：只有进入短切换窗口才以维护状态阻止写入（人类笔记写入、代理写入、
  Agent 写删、项目生命周期写入，以及注册、配置、嵌入和 Agent 创建等写入接口返回 409）。
  平台重启把未完成的 `running` 任务标记中断阶段，不自动重放安装、切换或迁移；切换前中断时原引擎
  保持有效，已切换指针的任务仅按已核验恢复点安全恢复，缺失恢复点则保持维护阻断。
- **文档**：同步更新架构说明、ADR-0002、ADR-0013、ADR-0014 与 README 的引擎管理、故障排查章节。

---

## [0.0.2] - 2026-12-23

本次版本把平台更名为 Memora，落地了显式存储布局与持久化的项目改名 / 目录迁移，
并修复了「单个异常项目会拖累同引擎下其他正常项目」的问题。升级方式：管理后台 → 平台升级 → 检查更新 → 升级。

### 新增

- **持久化的项目改名与目录迁移（ADR-0014）**：新增 `ProjectRenameTask` 迁移状态机
  （`prepared → directory_moved → committed`，异常时进入 `blocked`）与迁移 `0011`，
  为项目引入独立修订号。支持「只改显示名」或「同时移动目录」的可恢复迁移；迁移期间
  隔离未完成的任务，保护已登记项目在 Basic Memory 中的 UUID 绑定与既有内容。
- **显式、可校验的存储布局（ADR-0013）**：每个项目的目录由持久化的项目记录派生，
  新增迁移 `0008`；写入前拒绝符号链接、目录联接点、目录穿越和被替换的根目录。
  配置发布统一收敛到 `infrastructure/config.py`，保留未知顶层字段与未托管条目，
  隔离未知 / 归档条目，遵循 Basic Memory 的 permalink 重写规则。
- **只读存储视图**：新增 `GET /api/workspace/storage`，返回本人相对同步路径与目录状态
  （`missing` / `conflict` / `ready`），**绝不返回绝对路径、不启动引擎**；前端项目管理页
  新增「同步根目录」面板，可复制相对路径并查看缺失 / 异常 / 待同步提示。
- **全新部署演练与真实 BM 验收**：新增全新安装演练测试（两条初始化路径从零演练）、
  真实 Basic Memory 1.1.0 的三阶段验收链路（初始化 → 冷启动重启 → 再次检索；中断 →
  恢复发布 → 拒绝重复建库），以及 README 的「全新部署演练手册」。

### 变更

- **平台更名为 Memora（ADR-0012）**：发行版、CLI 命令、Python 包、环境变量前缀、数据目录
  统一为 `memora` / `MEMORA_`；同时保留 `basic-memory-platform` 命令、`BMP_` 环境变量、
  `basic_memory_platform` 导入和旧数据目录，用于原地升级与回退。

### 修复

- **隔离异常项目，不再拖累健康项目**：处于 `blocked` 状态（需人工介入、永不自动恢复）的项目
  不再阻塞同一引擎下其他正常项目的登记与检索 —— 此前某个项目 `blocked` 时，其他项目建库可能
  报 `409`、索引检索可能报 `503`。修复后异常项目继续被隔离，同时保留其上游 BM UUID 绑定与条目
  不被清理（ADR-0014 L20），其他项目照常登记与检索。
- **同步状态更准确**：当工作区仅剩 `blocked` 项目未解决时，正确报告「已同步」并清除
  `sync_pending`，避免 UI 长期停留在「待同步」。
- **前端静态资源缓存**：入口文档不再被浏览器启发式缓存滞留旧版界面，带哈希的 bundle 改为
  `immutable` 长缓存。
- **存储健壮性（A3–A5 复审）**：索引任务读取快照增加重试（修复 Windows 上并发替换临时文件时的
  `PermissionError`）；首次初始化可在中断后幂等恢复；引擎未就绪时向量统计以「未知」而非 `0` 报告。

---

## [0.0.1] - 2026-12-19

首个公开发布版本，把**自托管 Basic Memory** 的安装、配置与管理打包成一个浏览器控制台。

### 新增

- **独立自托管的控制平面**：账号与套餐管理、工作区仪表盘、用户运行时隔离，一个浏览器即可完成
  绝大多数管理工作。
- **首次运行向导与共享引擎模式**：在浏览器里输入安装码，按向导完成初始化；支持多个租户共用
  同一个引擎（shared engine）的部署模式。
- **自定义嵌入（Embedding）API 端点**：初始化时可配置自己的嵌入服务端点。
- **原地自升级**：管理员在「系统管理后台 → 平台升级」中检查更新、下载、校验 SHA256、执行迁移、
  切换版本指针并原地重启；服务器保留最近三个版本，可随时回滚。
- **Obsidian 风格知识工作区**：Markdown 编辑、`[[双链]]` 引用与知识图谱，笔记保留最近 30 次
  修改前的版本快照。
- **Agent 集成**：为每个启用的 Agent 隔离私有项目，并提供带鉴权的 REST 与 MCP 工具；支持显式
  共享项目与社会化的跨项目范围检索。

### 修复

- 向量索引可恢复：索引失败后可以重试与重建，不再需要推倒重来。

---

[0.0.4]: https://github.com/Sustainedg/Memora/releases/tag/v0.0.4
[0.0.3]: https://github.com/Sustainedg/Memora/releases/tag/v0.0.3
[0.0.2]: https://github.com/Sustainedg/Memora/releases/tag/v0.0.2
[0.0.1]: https://github.com/Sustainedg/Memora/releases/tag/v0.0.1
