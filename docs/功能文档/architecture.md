# 架构规划

> 第一阶段已实现用户侧主要流程，运行时同步与故障恢复仍需验收。见[第一阶段核查](phase-one-review.md)。第 1 节描述现状，后续为设计和验收目标。阶段二每个可用 Agent 独占一个私有 Project。阶段三采用[独立共享项目与显式成员](../decisions/0004-shared-projects.md)。

架构边界决策记录见 [ADR-0001](../decisions/0001-project-authorization-boundary.md)。
引擎安装和版本接口的生命周期见 [ADR-0002](../decisions/0002-installation-jobs.md)。锁定版引擎交付、镜像内置环境、启动自动同步与隐藏引擎管理见 [ADR-0017](../decisions/0017-pinned-engine-delivery.md)。知识引擎端口化与 Basic Memory 防腐层边界见 [ADR-0015](../decisions/0015-knowledge-engine-interface.md)。平台自身升级与回滚见 [ADR-0011](../decisions/0011-platform-self-upgrade.md)。

模块清单、模块间交互链路、功能与模块的对应关系、以及各项约束的落地方式，见 [前后端架构总览](architecture-overview.html)。

## 1. 当前实现

[ADR-0010](../decisions/0010-maintenance.md) 规定共享引擎维护任务、注册互斥和建库恢复。平台配置按启动参数与持久化部署文件解析为只读对象，不向进程环境写入密钥。

空目录首次部署由 CLI 启动独立的[初始化向导](../decisions/0009-first-run.md)。完成后同端口启动正式平台。已有部署继续使用原启动与迁移流程。

运行时有 isolated 与 shared 两种部署方式，详见 [ADR-0008](../decisions/0008-shared-engine.md)。下文个人引擎配置、维护和数据库描述适用于 isolated。shared 将这些职责集中到管理员，共用一个回环 API 进程和引擎数据库。

平台唯一锁定 Basic Memory 版本（`infrastructure/runtime/environments.py` 的 `PINNED_ENGINE_VERSION`，当前 `1.1.0`），管理员不再从 PyPI 选择版本，Dockerfile 的构建版本由一致性单测强制与之一致；Docker 镜像在 `/opt/memora-engine` 预装只读独立 venv 并通过 `MEMORA_BUNDLED_ENGINE_DIR` 提供给容器，本机 Windows/Linux 由真实 `memora` 启动后的后台同步自动安装到 `basic-memory-environments/<UUID>/`（离线 `TestClient(app)` 默认不触发，失败不自动重放；后台不提供重试按钮，受控重试由部署维护人员按一次性启动参数执行）。

引擎解释器只由部署级指针 `engine-runtime.json` 决定：未设置指针时优先使用 legacy `basic-memory-runtime` 兼容环境，其次使用镜像内置且版本 `<= PINNED_ENGINE_VERSION` 的 bundled 环境，否则报告 missing 供启动同步修复。指针带 `source: "managed" | "bundled"`（兼容旧 JSON 缺省 managed）：managed 严格校验 `basic-memory-environments/<UUID>/` 与版本；bundled 仅接受版本等于指针版本或等于平台锁定版本且 `>= pointer.version` 的内置环境，拒绝未锁定的更高版本，内置环境缺失时报告 missing 而非永久 `invalid_pointer`；指针 JSON 损坏、字段非法或符号链接仍拒绝启动且不回退旧环境。候选版本使用最终路径创建独立 venv，不移动、不改动当前活动环境。候选安装与预检共用部署级互斥，已运行引擎读写与本地笔记读写不受影响。用户机默认跳过重型沙箱预检，仅执行 30 秒导入验证；`run_preflight=True` 仍保留完整 `EnginePreflightService` 流程供 CI/回归使用。预检的隔离引擎进程由 `infrastructure/runtime/preflight.py` 单独调度，只服务临时沙箱，不复用 `manager.py` 的产品进程调度。安装使用 `<DATA_ROOT>/pip-cache` 持久化缓存、`pip --timeout 60 --retries 5`、可配置镜像/代理环境变量，并以无输出且无新包落盘的空闲超时（默认 300 秒）取代 900 秒总时长硬超时；后台旧取消/提交接口已退役（见下）。

- 引擎同步与恢复由部署进程在启动时统一决策（`InstallationService.recover` → `ensure_pinned_engine`）：先读持久任务与活动环境状态，再决定是否创建任务；损坏/不可读的 `installation.json`、维护阻断、无效指针/环境、高于锁定版本的活动版本或持久指针、不可识别版本、运行中任务、无法解析的部署/引擎数据库地址和安装/索引/平台升级冲突均不自动创建任务、不自动降级、不覆盖现场。部署人员只能在受控重启时通过一次性只读启动参数 `MEMORA_ENGINE_RETRY_JOB_ID` 对启动前已落盘的最近 `failed`/`rolled_back`/`interrupted` 终态任务 ID 发起全新任务（新 ID、新幂等键、只同步当前锁定版本；本次启动由 running 恢复的 interrupted 不生成资格），参数不会被传给 BM 或 pip，也不写入持久配置（ADR-0018 草案）。`GET /api/admin/engine/status` 与概览增量返回 `pointer_version`、`version_incompatible` 及高版本告警；持久指针或活动版本高于锁定时拒绝自动同步、显式重试与切换降级。首次安装依据可验证证据判定：无指针、无活动旧环境、无本地 SQLite 数据库；PostgreSQL 另需向导建库留下的 `engine-provision.json` 与可信部署/受管 shared 配置一致，并经有界受信连接核对 `basic_memory_shared` 的库名、实际 OID、所有者及无非系统关系/非 `public` schema 的空库状态（首次切换成功后删除，直接使用同版环境时仅清理结构有效的过期记录；缺失、损坏、配置偏离、非空、换库或权限不足均按已有数据处理），缺少证明或已有旧指针/解释器/数据时继续走恢复点路径并保留 `recovery_point_unavailable` 保护；损坏建库日志按无证明处理并保留原文件，仅在需证明 PG 首装时有界读取，SQLite 部署不读取该日志。数据库 URL 解析统一捕获 `sqlalchemy.exc.ArgumentError`，非法地址不探测、不输出凭据、不影响管理面启动。旧向活动解释器原地 `pip install` 的 `install_or_upgrade` / `install_package` 已移除；候选安装、恢复点、受控切换与回滚保持。`InstallationService.start` 在服务锁内、任何写入前检查恢复未决（候选清理失败、终态写入失败或残留候选/已切换指针），旧 Web 写入口与同键回放同样拒绝且不改旧快照。

- 后端是 Python、FastAPI 和异步 SQLAlchemy，代码分层为 api（路由与依赖注入）、application（用例服务与 `application/ports/engine.py` 引擎端口定义）、domain（领域规则与模型，含 `domain/engine.py` 纯值对象与能力声明）、infrastructure（数据库、配置、笔记存储、适配器与 `infrastructure/engines/` 引擎实现）；app.py 只负责应用组装和进程生命周期。
- 平台元数据包含 User、Workspace、Project、ProjectRenameTask、Agent、AgentCredential、ProjectAgentGrant 和 AuditEvent。一个 User 通过唯一的 owner_id 拥有一个 Workspace。WorkspaceMember 尚未实现。
- 用户数据位于 MEMORA_DATA_DIR/users/{user_id}/，只包含 config/ 与 project/ 两类内容；每个项目是 project/ 下的一个以项目名命名的目录（初始项目为 project/个人知识库/）。相对同步根为 users/{user_id}/project/。独立模式传入个人配置目录，共享模式传入 MEMORA_DATA_DIR/shared-engine/config。GET /api/workspace/storage 只向本人返回这些相对路径与目录状态（missing、conflict、ready）和登记状态（registered、unregistered；归档项目为 archived），绝不返回绝对路径，也不允许客户端提交根路径。
- 项目列表的 `available` 表示本地目录当前能否访问。不可用的活动项目保留管理入口，个人统计只汇总可用项目，管理概览通过 `unavailable_projects` 标明未计入内容统计的数量。已登记目录缺失时保留引擎启动保护，其他项目仍可使用本地笔记和图谱。详见 [ADR-0016](../decisions/0016-external-project-changes.md)。
- MEMORA_DATABASE_URL 决定部署数据库类型。独立模式按 Workspace 创建 SQLite 文件或 PostgreSQL 数据库。共享模式每个部署使用一个引擎库，与平台库分开。
- 平台更名为 Memora：发行包、命令、Python 包和环境变量前缀分别是 `memora`、`memora`、`memora` 和 `MEMORA_`。旧命令、`BMP_` 变量、旧包名和旧数据目录通过 `compat/` 与回退读取保留，见 [ADR-0012](../decisions/0012-memora-rename.md)。
- Basic Memory 作为独立安装包运行。独立模式为每个活跃 Workspace 启动一个回环 API 子进程。共享模式由后台启动一个回环 API 子进程，禁止通用代理。
- 日常业务链路已收口为知识引擎防腐层：`domain/engine.py` 定义纯值对象、能力与统一错误；`application/ports/engine.py` 定义 `EngineRuntimePort`、`ProjectRegistryPort`、`SearchEnginePort`、`IndexingPort`、`EngineConfigPort`、可选 `EngineProxyPort` 及预留 `upgrades` 槽位。BM 协议方言、配置、项目登记、搜索、代理、索引适配、进程运行时与 worker/server 入口集中在 `infrastructure/engines/basic_memory/`；`application/`、`api/` 只经端口访问引擎，静态边界由 `tests/test_architecture.py` 守卫（未重构的 C1/C2 预检、切换、恢复、安装、平台自升级及首次向导 PostgreSQL `asyncpg` 为首轮显式最小豁免）。`manager.py`、`infrastructure/config.py`、`infrastructure/runtime/registry.py`、`notes/views.py`、`notes/adapter.py` 保留为过渡转发壳；C1/C2 升级模块继续与 `BasicMemoryRuntime` 共享同一进程/锁/维护状态，二期再以 `EngineUpgradePort` 收口。首轮不新增数据库迁移，不改变既有目录布局与外部 API 契约。
- 引擎候选预检只在临时沙箱中进行：合成两个用户与五个项目（中文名、含空格名和 Agent 前缀目录），跨版本时由旧版本真实创建临时 SQLite 或 PostgreSQL 库及其副本，重写并核验所有绝对路径、配置、数据库连接和回环端口，候选进程不得写回原目录、原数据库或继承个人密钥。能力结果区分 passed、failed、not_applicable 和 unverified；任一项 failed 或 unverified 都不记录为已验证，安装包版本一致或 HTTP 200 不足以放行。兼容记录写入部署级 `engine-compatibility.json`，按平台版本、BM 来源与目标版本、模式、数据库、操作系统和功能配置区分，不含绝对路径；`GET /api/admin/engine/compatibility` 仅管理员可读，损坏记录报告 invalid 而不是猜测。
- 候选预检未通过（包括返回 `verified=false` 的记录而非抛出异常）时，候选环境同样被删除；只有已验证的候选环境保留供后续切换使用。引擎进程环境变量改为显式白名单，未列出的主机变量与凭据不会传入引擎进程。
- 受控引擎切换沿用管理员安装任务，阶段持久化为「候选安装 → 能力验证 → 备份核验（生成可验证恢复点）→ 停旧进程 → 切换 → 业务复验 → 完成 / 自动恢复 / 维护阻断」。S2 起后台只读：`POST /api/installation/install`、`/upgrade`、`/cancel` 固定返回未登录 401、普通成员 403、管理员 410（`Cache-Control: no-store`，固定说明「引擎随平台版本交付，请联系部署维护人员。」），不解析版本或幂等键、不访问任务服务、无副作用并从 OpenAPI 隐藏，动态 `/api/installation/{action}` 分发已移除；任务由启动决策（lifespan 自动同步/一次性部署重试）创建，资源互斥仍由 `InstallationService.start` 的 409 语义保证。`GET /api/installation`、`/local`、`/job` 与 `GET /api/admin/engine/status` 禁止缓存且不访问外网，`/api/admin/engine/status` 与 `/api/admin/overview` 增量返回 `pinned_version`、`sync_required`（状态接口另含 `auto_sync_enabled`），概览另返回最近任务 `job_id`/`job_status`。候选安装与预检期间保持已运行引擎和本地笔记读写；只有进入短切换窗口才以维护状态阻止写入。跨版本升级切换前必须生成并核验包含旧指针/旧环境标识、引擎配置、SQLite 数据库快照、项目目录文件和平台项目映射的部署级恢复点；缺少可验证恢复点（包括 PostgreSQL 无本地可验证快照）禁止切换；首次安装且无既有本地引擎数据库（`memory.db`）时可跳过空恢复点，失败时回退指针。切换只激活本次验证通过的确切 `CandidateEnvironment.environment_id` 或镜像内置 bundled 环境，并原子替换 `engine-runtime.json`。发布前持久化恢复点需求、原指针存在性与本次完整指针摘要；在线尚未尝试发布时外部指针变化直接按冲突处理，恢复前及最终替换/删除指针前均复核当前指针仍匹配本任务发布证据（在线与重启共用判定，不宣称跨进程原子保证）。切换后的业务复验失败会先停止新引擎，恢复前先把当前指针分类为 `unchanged`/`candidate`/`foreign`：仅 `candidate`（能确认本任务刚发布）按恢复点同时恢复旧指针/旧解释器、配置、数据库、被改写文件及项目映射并验证旧版可用；外部冲突或无法确认归属时保留当前指针、恢复点与候选现场并进入维护阻断，不覆盖旧数据也不报告已恢复；恢复不完整同样保持维护阻断并输出不含绝对路径或密钥的恢复指引。发布意图或关键持久化失败时不继续发布；成功/回滚/失败终态可靠落盘后才清理恢复点并释放维护，终态落盘失败保留维护与可核验现场或由重启完成可核验回滚；成功落盘后清理前中断不会回滚已成功升级。平台重启把未完成的 `running` 任务标记中断阶段，不自动重放安装、切换或迁移；已核验恢复点但重启时缺失或损坏的升级/旧版本/维护任务不会退化为首次安装，保留指针、候选与残留现场并阻断维护；已切换指针或被外部改变的任务按同一指针归属判断安全恢复（含原子替换成功但状态未落盘的窗口）或阻断维护。管理员状态接口只读返回活动环境/指针损坏告警和兼容上下文，兼容记录按平台版本、BM 来源与目标版本、模式、数据库、OS 和功能配置区分；管理界面移除「引擎管理」页与选版本 UI（`/admin/engine` 保留重定向），平台概览完全只读，展示版本状态、同步进度、任务 ID、失败/维护原因与恢复提示（不提供选版、同步、重试或取消操作），`SharedMaintenance` 迁至「共享引擎设置」；旧客户端刷新前端并停止重试。
- 人类用户 JWT 保护项目路由。项目列表、摘要、图谱、笔记读写和 Basic Memory API 代理都校验认证用户所属的 Workspace 与平台 Project ID；兼容笔记路由只访问默认项目。
- 平台认证依赖统一处理缺失和失效的用户凭证，返回 401 和 `WWW-Authenticate: Bearer`。管理员权限不足返回 403。前端只在 401 对应当前令牌时通知登录失效。
- 用户可创建、切换、设置默认、改名、归档和恢复 Project。Project 维护独立于 `permission_version` 的 `revision`。改名默认只改显示名。显式移动目录时，`ProjectRenameTask` 保存源和目标、修订号、目录身份、文件清单和已核实的 BM 项目 UUID。排空读写后同卷排他移动，在数据库提交前、重新登记时及开放访问前复验目录。发现两端共存、替换、新写入或归属不明时保留现场并转为 `blocked`。未决项目禁止人类与 Agent 访问，普通发布排除这些项目。
- 项目归属证据 `project_ownership_evidence` 只在可信检查点写入：项目创建/初始化、人类笔记创建/更新、Agent 创建/更新/删除。证据保存目录名和目录清单（根目录设备号/文件标识、相对路径、文件大小与 SHA-256）；读取、搜索与导出不刷新证据。外部改名后，`GET /api/workspace/projects/{project_id}/reassociation-candidates` 只列出本人工作区内未被占用、非链接、非归档且与当前证据完全一致的直接子目录，返回短期候选 ID、目录名和过期时间，不返回路径；`POST /api/workspace/projects/{project_id}/reassociate` 只接受候选 ID、期望修订号和请求号，服务端在项目锁与索引维护互斥内复验证据、占用与目录清单，再沿用 B1 任务、发布与登记恢复流程完成重新关联，不移动文件。缺失原目录绝不会被自动创建、扫描认领或按相似名称匹配；无法证明归属时保留离线恢复路径，未知内容不沿用已有 Agent 授权。已绑定或已登记目录缺失时拒绝普通发布并保持待同步，未决项目继续排除。
- 项目变更按 Workspace 加锁。`Workspace.sync_pending` 记录待同步状态。只有当前迁移可临时发布复验通过的目标。已登记项目先用原 UUID 向 BM 更新路径，再同步配置并核验映射。启动恢复、后台重试和手动 `POST /api/workspace/projects/sync` 均保护未完成登记的原 UUID，shared 下仅所属工作区能恢复该任务。普通项目读取不执行对账。详见 [ADR-0014](../decisions/0014-project-rename-relocation.md)。
- 「知识库与索引」支持模型验证、向量补齐、全量重建和任务状态恢复。先登记任务，再验证和写入候选配置。独立模式维护当前工作区的全部活动项目，共享模式由管理员在后台对所有工作区执行维护。状态轮询不扫描笔记目录。详见[向量索引运行手册](vector-index.md)和 [ADR-0007](../decisions/0007-vector-lifecycle.md)。
- 创建请求可携带 request_id，在同一 Workspace 内重试返回已创建的活动项目。数据库约束限制活动默认项目至多一个。归档保留文件和名称，原目录丢失时恢复返回 409。
- 内容请求通过 project_access 解析人类所有者、操作、项目和根目录，并在项目门内等待迁移排空后重新读取项目根。读取返回 SHA-256，平台编辑器更新时提交预期版本。history/{project_id} 下按相对路径摘要保存最多 30 份旧正文，适用于平台编辑器及 Agent 更新接口。
- Vue 3 前端使用独立页面组件、统一请求客户端和工作区状态。工作区设置从 API 获取枚举和范围，PUT /api/setup/settings 统一验证并原子替换配置。平台版本切换由管理员执行，单工作区重启由所属用户执行。
- [前端架构图](frontend-architecture.html) 与 [ADR-0006](../decisions/0006-frontend-spaces.md) 说明双入口和权限边界。Vue Router 以 /app 和 /admin 区分个人空间和管理后台。/app 打开笔记工作台，/admin 仅通过独立地址进入。设置中心的空间统计 GET /api/workspace/overview 只统计所属工作区的活动项目、笔记、已解析链接以及工作区未撤销凭据。GET /api/admin/overview 增加活动项目数，仍仅向管理员提供平台汇总。
- GET /api/me/profile 与 PUT /api/me/profile 按已认证用户 ID 读取和保存个人资料。迁移 0007_profile 增加 account_profile 表，头像只保存固定尺寸像素数据。资料版本冲突返回 409。
- 设置中心「项目管理」支持共享项目创建、成员授权。「我的 Agent」和「访问凭据」分别管理生命周期和凭据。顶部搜索框支持当前项目离线查找，以及选择多个项目进行全文、语义和混合检索。设置接口只允许白名单内的标量参数。
- 注册锁、运行时安装锁和 API 子进程登记是进程内状态；部署文档要求单实例运行。平台元数据使用 Alembic 版本化迁移，注册时把旧 notes 目录回填为默认 Project（历史部署仍保留其原始目录）。

[Agent MCP 接入指南](agent-mcp.md) 介绍客户端配置。平台在 /mcp/agent 提供无状态 Streamable HTTP。MCP 和 REST 共用 AgentMemory 应用服务，MCP 仅开放项目发现、笔记列表、读取、创建、更新、删除、搜索和图谱。

独立的 Agent Bearer 依赖构造 ActorContext。AgentService 每次校验活动私有项目绑定或共享成员授权。用户联合搜索从 JWT 对应的 Workspace 查找活动项目。授权完成后，两条路径共用 application/search.py 核对根目录和项目映射，再由 Basic Memory 在选定范围内检索。详见 [ADR-0003](../decisions/0003-agent-private-projects.md)。用户 JWT 可访问其 Workspace；如果把这个 JWT 或通用上游代理交给 Agent，Agent 就会获得用户级能力。

## 2. 目标与术语

平台中的 Workspace 和 Basic Memory 的 Project 是两个不同层级：

| 概念 | 含义 |
| --- | --- |
| User | 平台的人类账号。当前一个 User 拥有一个 Workspace。 |
| Workspace | 平台的租户和数据隔离边界。用户拥有其中所有 Project。 |
| Project | Basic Memory 中的独立知识库，有自己的笔记、图谱和搜索索引；平台用它作为首要授权边界。 |
| Agent | 归属一个 Workspace 的服务主体，用独立凭证访问被授权的 Project。 |
| ProjectAgentGrant | 对某个 Agent 在某个 Project 上的额外权限授予，用于共享 Project 的读取、写入和删除权限。 |
| ActorContext | 每个请求由已验证凭证和数据库关系构造的主体上下文。 |

Basic Memory 文档把 Project 定义为相互独立的知识库；各项目的笔记、图谱和搜索索引相互隔离。文件夹仍是 Project 内部的组织方式，不等同于 Project，也不承担访问控制。[Projects and folders](https://docs.basicmemory.com/concepts/projects-and-folders)

“共享”在本文中指 Workspace 内共享，不指公开到互联网。后续 UI 和 API 使用 workspace_shared 这一明确术语；任何匿名公开分享都属于单独功能。

## 3. 设计原则

1. **Workspace 隔离始终优先。** 所有 Project、Agent、凭证、路径、索引和任务都属于一个 Workspace；跨 Workspace 的对象 ID 或路径不能改变访问范围。
2. **Project 是默认授权边界。** Project 内的笔记继承其 Project 权限。初始版本不实现逐笔记 ACL；只有出现同一 Project 内需要不同可见范围的需求时再增加。
3. **用户拥有 Workspace 内的全部 Project。** 用户可以创建、切换、分享和管理自己的 Project。平台管理员权限不自动意味着可以读取笔记内容。
4. **Agent 是独立主体。** Agent 不使用人类 JWT。Agent 的 Workspace 和 Agent ID 从服务端凭证及数据库关系推导，客户端不能自报。
5. **Project 权限在每次请求中检查。** 不以隐藏前端按钮、目录名、默认 Project、MCP 工具说明或长期 token 中的旧权限代替后端检查。
6. **稳定 ID 用于授权，名称只用于展示。** 平台 Project ID 与 Basic Memory 外部 Project ID 建立映射；项目名称和路径可修改，不能作为唯一授权依据。
7. **所有访问面复用同一授权策略。** 列表、读写、搜索、图谱、向量检索、预览、导出、附件、缓存和上游适配都必须按 Project 授权。
8. **Basic Memory 是存储与检索适配器，不是平台授权层。** Agent 只能通过平台的受限 API 或 MCP 门面访问。不能把用户 JWT、未过滤的 /api/memory 代理、上游服务地址或 Workspace 文件挂载给 Agent。
9. **检索阶段执行授权。** 搜索只能查询当前主体有权访问的 Project；禁止先跨 Workspace 或跨私有 Project 搜索，再从响应中删掉无权结果。
10. **路径是存储定位，不是 ACL。** 平台创建或挂载的项目路径必须经过规范化、根目录包含检查和符号链接检查；Agent 不能提交任意服务器路径。

## 4. 项目可见范围与授权规则

| Project 可见范围 | Workspace 用户 | 所属 Agent | 同 Workspace 其他 Agent | 其他 Workspace Agent |
| --- | --- | --- | --- | --- |
| user_private | 可读写和管理 | 不可见 | 不可见 | 不可见 |
| agent_private | 可读写和管理 | 可读写 | 不可见 | 不可见 |
| workspace_shared | 可读写和管理 | 无所属 Agent | 显式授权，默认不可见 | 不可见 |

规则补充：

- 新建的 Agent 私有 Project 默认是 agent_private，并绑定 owner_agent_id。
- 既有用户笔记迁移为 user_private，不自动开放给新 Agent。
- workspace_shared 仅对同一 Workspace 中获得授权的活动 Agent 提供读取权限。共享 Project 的写权限由用户按 Agent 授予；没有 can_write 时拒绝新增、编辑和移动。删除是独立的破坏性动作，只有用户或同时持有 can_write 与 can_delete 的 Agent 才能执行。
- 用户可以管理其 Workspace 中所有 Project。平台管理员只能访问聚合健康信息，不能绕过用户授权读取正文。
- Agent 不可创建任意服务器路径下的 Project，也不可删除 Project、变更可见范围或授予其他 Agent 权限。
- 对 Agent，资源不存在与无权访问可统一返回 404，避免通过 ID 枚举 Project。

### 每请求授权顺序

1. 从已验证凭证构造 ActorContext，并确认 Agent 处于 active 状态。
2. 按平台 project_id 和 ActorContext.workspace_id 查 Project；不匹配、非 active 或不存在时，Agent 请求统一返回 404。授权通过后，依赖上游的操作还需检查运行时和项目映射。
3. Workspace 用户是本 Workspace Project 的所有者，可以管理项目及笔记。
4. Agent 对 user_private Project 一律拒绝；对 agent_private Project 只在 owner_agent_id 等于当前 agent_id 时允许笔记读写。
5. Agent 对 workspace_shared Project 默认无权访问，授予 read 后可读；can_write 授权创建、编辑和移动；删除还要求 can_delete。
6. Agent 不能管理 Project 生命周期、可见范围、配置或授权。任何未列出的操作默认拒绝。

## 5. 领域数据模型

| 实体 | 关键字段与约束 | 作用 |
| --- | --- | --- |
| User | id、email、password_hash、is_admin | 人类账号；当前一对一拥有 Workspace。 |
| Workspace | id、owner_id、data_dir | 租户根。owner_id 唯一，保持当前一用户一 Workspace 的行为。 |
| Project | id、workspace_id、memory_project_id、name、root_path、state、visibility、owner_agent_id、permission_version | 平台 Project 注册表。memory_project_id 指向 Basic Memory 的稳定项目 ID；workspace_id 是授权归属；permission_version 用于共享权限变更后的缓存失效。 |
| Agent | id、workspace_id、name、status、created_at、disabled_at | Workspace 内的服务身份；只有 active Agent 可认证和访问项目。 |
| AgentCredential | id、agent_id、key_prefix、secret_hash、created_at、expires_at、revoked_at、last_used_at | Agent 凭证。密钥只在创建时显示一次，只存不可逆校验值，支持多凭证、过期、轮换和撤销。 |
| ProjectAgentGrant | workspace_id、project_id、agent_id、access、granted_by_user_id、created_at、revoked_at | 对 workspace_shared Project 的逐 Agent 权限。can_delete 只能与 can_write 同时授予。 |
| AuditEvent | workspace_id、actor_type、actor_id、project_id、action、result、request_id、created_at | 记录敏感授权及写入操作，不记录正文或密钥。 |

约束要求：

- Project 使用平台 UUID；每个 Basic Memory 项目映射到一个平台 Project，且属于同一个 Workspace。Project 的 (workspace_id, name)、(workspace_id, memory_project_id) 唯一；Project 和 Agent 均提供 (workspace_id, id) 唯一键供复合外键引用。
- ProjectAgentGrant 同时引用 Project 和 Agent 的 (workspace_id, id)，由复合外键保证二者属于同一 Workspace；服务层仍需按 ActorContext.workspace_id 过滤。
- visibility 第一批仅允许 user_private；第二批增加 agent_private 和 owner_agent_id；第三批增加 workspace_shared 和 ProjectAgentGrant。
- Agent status 至少区分 active 和 disabled。AgentCredential 可多条并存以支持平滑轮换；撤销状态由数据库检查，不把项目权限固化进长期凭证。
- ProjectAgentGrant 对 (project_id, agent_id) 建唯一约束；只对同 Workspace 的活动 Agent 生效。撤销保留历史记录，不物理删除授权审计。
- 平台生命周期使用 provisioning、active、deleting、deleted。active 表示平台项目可用。运行时注册与索引进度独立记录，离线文件操作可用时也可能尚未同步。涉及上游的操作必须确认当前映射，失败由显式对账任务重试。非 active 项目不可读取。
- 删除先将 Project 标为 deleting 并立即拒绝新的 Agent 请求，再清理 Basic Memory 注册和索引。默认保留 Markdown 文件；永久删除文件必须由用户明确选择并二次确认。
- Project 注册表是平台所有权和访问权限的权威来源。Basic Memory 项目配置是运行时执行目录；平台操作需可重试，并能对未完成的创建、删除进行修复或对账。
- 数据库 schema 使用 Alembic 等版本化迁移。生产启动不得依赖 create_all 或手写 ALTER 完成结构升级。

## 6. 请求链路和 API 边界

请求链路：

浏览器或 Agent 客户端 → 身份认证 → ActorContext → Workspace 归属检查 → Project 授权 → 应用服务 → BasicMemoryAdapter → 对应 Project 的 Basic Memory API。

执行步骤：

1. 人类请求通过现有用户登录认证；Agent 请求通过单独的 Agent 凭证认证。
2. 服务端从主体记录推导 Workspace；请求体和查询参数中的 workspace_id、agent_id 不作为身份依据。
3. 客户端传入平台 project_id。服务端确认该 Project 属于 ActorContext.workspace_id，并检查当前动作权限。
4. BasicMemoryAdapter 使用平台 Project 到 Basic Memory 项目 ID 的映射调用上游。Agent 请求必须显式绑定 Project，不能回退到 workspace default_project。
5. 请求完成后记录必要的审计元数据；日志不含正文、token、API key 或完整数据库连接串。

边界约定：

- 项目作用域 Basic Memory 代理只面向已认证的人类用户，并先将平台 Project ID 映射为 Basic Memory external UUID；转发经可选 `EngineProxyPort`（受 `capabilities.supports_http_proxy` 控制，shared 模式拒绝），并过滤敏感请求头。兼容 `/api/memory/{path}` 也必须带平台 project_id。Agent 不得复用此代理。
- Agent 使用独立的受限 API/MCP 门面。所有 Agent 工具最终调用共享的 Project 授权服务和 BasicMemoryAdapter。
- Project 列表只返回主体可见的项目。搜索多个 Project 时，服务端将请求限定到授权 Project 集合；不能接受不受限的 all_projects 参数。
- Project 创建、路径指定、可见范围变更、共享授权和删除属于用户控制面操作。
- Agent 默认调用项目作用域明确的受限 API/MCP 工具，不获得 Project 创建、删除、分享、平台设置或原始文件系统工具。
- Agent 不能传入 default_project 回退、不受限 all_projects 或 Basic Memory 外部 project_id 来绕过平台 project_id 授权。跨项目搜索请求必须是授权集合的子集。
- 若采用 Basic Memory MCP，单 Project 的 MCP 进程锁可以作为额外防护；它不能替代平台认证和 REST/API 授权。Basic Memory 的本地 MCP 文档描述了 BASIC_MEMORY_MCP_PROJECT 单项目约束；不把未认证的本地 MCP HTTP 端口暴露给 Agent。[Local MCP tools](https://docs.basicmemory.com/local/mcp-tools-local) [Configuration](https://docs.basicmemory.com/reference/configuration)

### 人类与 Agent API 契约

- 人类控制面提供 Workspace 下的 Project 列表、创建、选择、默认项目和管理操作。所有读取或写入笔记的端点都显式带平台 project_id。
- Agent 使用独立的 Bearer 凭证，可提供受限 REST API 和 Streamable HTTP MCP 门面；两者必须调用同一授权服务。
- Agent 的项目发现端点只返回当前可见 Project。阶段二只有 Agent 私有项目；阶段三增加共享项目。
- Agent 的笔记、搜索和图谱操作必须带 project_id。服务端先解析平台 Project，再校验动作权限，最后通过 memory_project_id 调用 BasicMemoryAdapter。
- Search 可请求一个或多个平台 Project ID；传入集合必须是当前授权集合的子集，包含任一未授权 ID 时整次请求拒绝。未指定 project_ids 时由服务端决定当前可见集合；绝不使用上游默认项目或 all_projects 绕过授权。
- 未授权 Project 对 Agent 返回统一 404。用户侧对自己 Workspace 内不存在和无权访问的对象可按现有 API 契约返回 404 或 403。

建议的资源形状如下，最终路径可随现有路由兼容性调整：

| 主体 | 示例资源 | 规则 |
| --- | --- | --- |
| 人类用户 | /api/workspace/projects、/api/workspace/projects/{project_id} | 只管理认证用户 Workspace 下的 Project。 |
| 人类用户 | /api/workspace/projects/{project_id}/notes、/graph、/search | 每个请求显式绑定平台 project_id。 |
| Agent | /api/agent/v1/projects | 只返回当前 Agent 可见项目。 |
| Agent | /api/agent/v1/projects/{project_id}/notes、/graph、/search | 认证 Agent 凭证，逐请求校验项目与动作权限。 |
| Agent MCP | /mcp/agent | HTTP Authorization Bearer 认证后进入同一套授权服务；不暴露上游 Basic Memory MCP。 |

Agent API 不提供任意 URL 转发、项目路径、配置文件或工具名透传。API schema 为每项操作声明 read、write 或 delete 动作，授权服务据此判定。


## 7. 存储、索引与运行时

- 平台元数据数据库负责 User、Workspace、Project、Agent、凭证及授权关系。
- 引擎进程、回环端口、安装锁、索引维护锁、平台升级锁与切换维护窗口由唯一的 `BasicMemoryRuntime` 实例持有，`memora/manager.py` 是共享同一实例的薄兼容转发层；Python 运行时只支持单实例部署直到跨进程协调实现。
- isolated 模式下每个 Workspace 有独立 Basic Memory 配置目录、API 子进程和数据库。一个 Workspace 内的多个 Project 共享该 Workspace 的上游运行时与数据库；Basic Memory 按 Project ID 隔离知识图谱和搜索数据，不需要为每个 Agent 复制一套数据。
- 新项目根目录位于用户自己的同步根下，例如 MEMORA_DATA_DIR/users/{user_id}/project/{项目名}/，目录名由平台从项目名派生并校验。不能让 Agent 或客户端传任意服务器路径；挂载已有目录只允许管理员配置的受控映射，普通用户和 Agent 不能提交根路径。GET /api/workspace/storage 面向本人只输出相对路径。
- 现有 notes 目录迁移为默认 Project 的根路径，避免迁移时改写笔记内容。
- 文件读写优先通过项目作用域明确的 BasicMemoryAdapter，以保持 Markdown、索引和向量状态一致。文件系统适配器仍负责安全路径处理、受控导入和兼容迁移。
- 搜索、图谱和向量查询在 Project ID 上执行。缓存键至少包含 workspace_id、project_id、actor_id、查询和授权版本。
- 继续单实例部署，直到 API 子进程登记、安装升级互斥和任务状态能够跨进程协调。

### 平台自身升级

- 平台以 wheel 发布，wheel 内含已构建前端；单个产物即一个完整版本，升级不依赖镜像重建。
- 发布目录在数据目录内（`releases/<版本>/`），活跃版本由 `releases/current.json` 指针记录。指针切换发生在校验、导入验证和数据库迁移之后，任何一步失败都保留原版本。
- 下载必须通过 SHA256 摘要校验；解压拒绝越界路径与符号链接；新代码须在独立解释器中导入且导入路径落在发布目录内。
- 升级接口属于系统管理后台，只对管理员开放。普通账号返回 403，未登录返回 401；同一时刻只允许一个升级任务，冲突返回 409。
- 重启替换运行中的进程映像，进程号不变；数据目录随容器保留，因此重建容器仍运行管理员安装过的版本。参见 [ADR-0011](../decisions/0011-platform-self-upgrade.md)。

## 8. 分阶段实施计划

### 阶段一：完成 Workspace 用户级隔离，并支持多个 Project

**目标：**用户只能访问自己 Workspace 的数据；每个用户可在自己的 Workspace 内管理多个 Basic Memory Project。

工作项：

- 为现有 User 和 Workspace 建立版本化迁移基线。
- 增加 Project 注册表和项目生命周期服务。
- 将每个用户现有 notes 目录登记为默认 Project；存量项目可见范围设为 user_private。
- 增加用户侧 Project 列表、创建、选择、设置默认项目及安全删除流程。
- 笔记、图谱、搜索和摘要 API 显式接收平台 project_id，并由服务端映射到 Basic Memory project_id。
- 将所有用户请求按认证用户的 Workspace 过滤；平台管理员概览仍只返回聚合信息。
- 收敛配置和代理行为，避免用户请求被转发到其他 Workspace 的运行时或路径。

完成门槛：

- 用户 A 只能列出和操作 Workspace A 的 Project；用户 B 同理。
- 对其他 Workspace 的 Project ID、Basic Memory ID 和路径进行猜测不能跨租户读取或写入。
- 创建、设置默认项目、索引和删除失败后状态可恢复或可重试。
- 旧用户的 notes 内容和路径保持可读，且没有意外向 Agent 开放。

### 阶段二：Agent 私有 Project

**目标：**每个 Agent 使用自己的身份，默认只能访问自己的私有 Project。

工作项：

- 增加 Agent、AgentCredential、ActorContext 和撤销/轮换流程。
- 创建 Agent 时为其创建 agent_private Project，设置 owner_agent_id。
- 增加 Agent API/MCP 门面，并复用 Project 授权服务和 BasicMemoryAdapter。
- Agent 默认只能列出、读取、搜索、写入自己的私有 Project；不提供共享 Project 能力。
- 禁止 Agent 使用人类 JWT、通用 /api/memory 代理和原始上游监听地址。
- 私有 Project 的搜索、图谱、预览、导出和附件操作都按同一 Project 约束。

#### Agent 身份与私有项目契约

- Agent 在 Workspace 内由用户创建和禁用；第一版不允许 Agent 自行创建其他 Agent 或管理 Project。
- 创建 Agent 时平台同时建立一个 agent_private Project。通过 (workspace_id, owner_agent_id) 复合外键关联 Agent，并对非空归属建立唯一约束。仅在恰好有一个可用私有 Project 时激活 Agent。重试、轮换凭证和切换用户默认项目都不能新增或替换该绑定。归档前先禁用对应 Agent。
- 凭证由平台生成高熵随机 secret，响应只显示一次；数据库存 key_prefix 和 secret_hash。每个请求检查 Agent active、凭证未过期且未撤销。
- 凭证只证明 Agent 身份，不携带项目授权列表。每个请求实时查询 Agent 和 Project 关系，确保禁用、撤销与后续授权变更及时生效。
- Agent 私有 Project 的所属 Agent 可读写和删除自己的笔记，但不能删除 Project、修改 Project 可见范围、调整配置或访问同 Workspace 的 user_private Project。
- Agent API 不接受 body 中的 agent_id 或 workspace_id；权限上下文由凭证查库得到。Agent 路由不调用人类用户 JWT 依赖。
- 如使用 MCP，Agent 通过带 Agent Bearer 凭证的平台代理 MCP 门面连接。可在平台内部再用 Basic Memory 的单 Project MCP 锁约束上游工具；不能把无认证的上游 MCP HTTP 端口直接交给 Agent。
- 禁用 Agent 立即拒绝新请求、撤销其全部凭证。其 Project 文件保留并由 Workspace 用户管理；删除 Agent 前需先将项目转成 user_private、转交给其他 Agent 或显式删除。

完成门槛：

- Agent A 不能通过项目枚举、项目 ID、note ID、路径、memory:// 标识符、搜索、图谱或代理路由访问 Agent B 的私有数据。
- 其他 Workspace 的 Agent 即使猜中 ID 也不能访问。
- 凭证撤销或 Agent 禁用后，请求立即被拒绝。
- Agent 无法自授予权限、切换 Project 可见范围或删除 Project。

#### 阶段二的逐请求权限判定

- 先验证 AgentCredential，再检查 Agent.status=active、凭证未过期且未撤销；任何一项失败均返回 401。
- 从 Agent 记录读取 workspace_id。客户端传入的 workspace_id 和 agent_id 不参与身份解析。
- 用平台 project_id 查 Project，并同时校验 Project.workspace_id 与 Agent.workspace_id 相同、Project.state=active、visibility=agent_private、owner_agent_id=Agent.id。
- 只有以上检查全部通过，才允许向 Basic Memory 发送项目作用域明确的读写请求。Agent 不可读同 Workspace 的 user_private Project，也不能因为猜到 Basic Memory memory_project_id 而绕过平台 ID 检查。
- 授权信息不放进长期 Agent 凭证。权限以每请求数据库状态为准；若以后加权限缓存，必须在 Agent 禁用、凭证撤销或项目改属时失效。
- 无效凭证或禁用 Agent 返回 401；Agent 无权访问的 Project 对外统一返回 404。认证和授权失败都不包含其他 Project 的名称或路径。


### 阶段三：Workspace 共享 Project 与读写权限

用户创建独立的 workspace_shared Project。初始成员为空，用户可以给同一 Workspace 的多个 Agent 逐一授权。既有私有项目保持原绑定。设计与接口见 [ADR-0004](../decisions/0004-shared-projects.md)。

#### 共享权限判定

- 当前实现以 access 表示累积权限。read 允许读取，write 包含读取和写入（can_write），delete 还允许删除笔记（can_delete）。none 表示无有效授权。
- 项目发现、笔记、预览、单项目本地与索引搜索、图谱、导出和附件都按服务端身份授权。授权与内容结果均不在平台缓存，REST 和 MCP 的 Agent 响应禁止缓存。
- 写入与授权管理共用单实例工作区锁。已获得锁并通过授权的写操作先完成，再提交撤权。撤权后新请求立即拒绝，已授权读取可完成。
- 网页、Agent REST 和 MCP 支持单项目及显式多项目的全文、向量和混合检索，见 [ADR-0005](../decisions/0005-agent-search.md)。当前未开放 Agent 移动笔记。

#### 写入冲突与共享搜索

- 所有共享写接口执行写权限检查后再调用 BasicMemoryAdapter；路径、笔记 ID 和 memory:// 标识符解析到的最终 Project 必须与已授权 project_id 一致。
- 搜索单个项目时只向上游传对应 memory_project_id。跨 Project 搜索先验证请求的每个 Project ID，再把已授权 ID 集合传给适配器；不能先搜全 Workspace 再过滤结果。
- 撤销权限后新请求必须拒绝。已开始执行的写请求在释放工作区锁前完成。
- 未来若增加缓存，缓存键须包含 actor_id、project_id 集合、permission_version 和查询条件；共享或 grant 更新后相关缓存失效。

#### 阶段三权限矩阵

| 主体与 Project | 发现 | 读取 / 搜索 / 图谱 | 创建 / 编辑 / 移动 | 删除笔记 | 管理 Project 或授权 |
| --- | --- | --- | --- | --- | --- |
| Workspace 用户，对本 Workspace | 可见 | 允许 | 允许 | 允许 | 允许 |
| Agent，对自己的 agent_private Project | 可见 | 允许 | 允许 | 允许 | 禁止 |
| Agent，对其他 Agent 的 agent_private Project | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |
| Agent，对 user_private Project | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |
| 同 Workspace Agent，无有效授权 | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |
| 同 Workspace Agent，有 read | 可见 | 允许 | 拒绝 | 拒绝 | 禁止 |
| Agent，对 workspace_shared Project，有 can_write | 可见 | 允许 | 允许 | 拒绝 | 禁止 |
| Agent，对 workspace_shared Project，有 can_write 和 can_delete | 可见 | 允许 | 允许 | 允许 | 禁止 |
| 其他 Workspace 的 Agent | 不可见 | 拒绝 | 拒绝 | 拒绝 | 禁止 |

#### 授权更新和并发语义

- share 操作由 Workspace 用户发起；仅在创建独立项目时设置 workspace_shared。
- 授权写权限时，ProjectAgentGrant 必须关联同 Workspace 的活动 Agent。can_delete 必须同时具有 can_write。
- 归档（unshare）或撤销 grant 时在同一事务中撤销权限并递增 permission_version。上游配置或文件同步失败不能恢复已撤销权限。
- 授权变更对变更提交后的新请求立即生效。成员权限更新携带 version，旧版本返回 409。
- 写入使用 expected_sha256 或 revision 做乐观并发控制；版本冲突返回 409，不静默覆盖。
- can_delete 是破坏性权限，UI 单独展示；撤销共享写权限同时撤销 can_delete。归档时撤销所有有效 ProjectAgentGrant，恢复不会自动授权。
- AuditEvent 记录 grant、revoke、share、unshare、write、delete 的操作者和结果；不记录笔记正文。

完成门槛：

- 同一 Workspace 的多个 Agent 可访问共享 Project；任何其他 Workspace 的 Agent 都不能访问。
- 共享只读 Agent 的所有写操作都被拒绝；获得写权限的 Agent 只能写授权 Project。
- 搜索和图谱不会返回未授权 Project 的标题、路径、结果或关系。
- 共享撤销、写权限撤销和 Agent 禁用能立即生效并留下审计记录。

## 9. 后续范围

首三阶段不实现 Workspace 多人成员模型、跨 Workspace 项目分享、匿名公开笔记链接和同一 Project 内的逐笔记 ACL。它们需要单独的授权模型和安全验收，不通过复用 Agent 凭证或放宽 Project 边界解决。

首三阶段完成前，不允许 Agent 直连 Basic Memory API/MCP，不向 Agent 暴露 Workspace 文件系统，也不把人类用户 JWT 转交给 Agent。

## 10. 上线验收总表

- 用户之间的 Workspace、Project、笔记、搜索、图谱、向量、预览、缓存和导出均隔离。
- Agent 只能访问自己的私有 Project 和明确授权的共享 Project。
- 授权在写入前及检索前执行，而不是在响应后过滤。
- 用户可以管理本 Workspace 的 Project；平台管理员不能因管理员身份读取正文。
- Project 路径不能穿越 Workspace 根目录，也不能通过符号链接逃逸。
- Agent token、用户 JWT、第三方 API key 和数据库连接串不进入模型工具参数、普通日志或错误消息。
- 创建、授权、撤销、禁用和敏感写入都有可审计事件。
- 所有 schema 变化有迁移；旧库升级后现有用户笔记保持 user_private。
