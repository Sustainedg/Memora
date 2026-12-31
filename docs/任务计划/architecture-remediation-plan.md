# Memora 架构整改执行方案｜引擎交付、笔记保存与项目服务

**交付给 DeepSeek，基线 `fa50fbe` 加现有工作树。** 以下三项为待执行目标。完成后结束本轮整改，回到产品功能开发。

| 顺序 | 要解决的问题 | 执行范围 | 结束条件 |
|---|---|---|---|
| 1 · P0 | 引擎版本已锁定，后台仍能发起变更 | S0–S3 · 第 3–6 节 | 引擎随 Memora 发布，后台只读，部署侧可恢复，按实测记录发布限制 |
| 2 · P1 | 保存一篇笔记可能需要读取整个项目 | R4a、按证据决定的 R4b · 第 7 节 | 给出请求耗时与锁等待基线。只保留有稳定收益且保护等价的改动 |
| 3 · P1 | ProjectService 同时处理目录归属、登记和同步 | R5a、R5c、R5d · 第 8 节 | 收紧类型，分离上述职责，调用方不再访问私有发布方法，行为验证通过 |

## 1. 可直接复制的首轮指令

> 请按本文执行第一轮 S0、S1，按顺序独立验证并交接。先读 AGENTS.md 和第 2 节相关文档，核对 HEAD 与工作树，保留未提交和未跟踪文件。只使用临时数据根、可丢弃数据库和合成笔记。S1 只交接，不单独发布，不提前关闭 Web 入口。按第 9 节列出通过、失败、跳过、未验证及真实证据。禁止靠删减测试、放宽检查或用 mock 替代真实验收。不要自动提交、推送或发布。

**后续执行顺序**　S1 的独立恢复路径验证通过后，成套交付 S2 的前后端、演练和文档，再按 S3 核实发布范围。随后独立执行 R4 和 R5，每批用上一批已验证的代码作基线，分开提交复审。发版环境缺失只阻断相应发布声明，不妨碍独立的临时目录测量。不得把性能优化和职责搬迁混在同一批。

每批同步更新受影响的类型、测试、契约和说明。新增可自动判断的约束要有检查和反例。若现有实现已经满足目标，只补缺失证据。

## 2. 当前依据和范围变化

命令从仓库根执行。后文 `api/`、`application/`、`infrastructure/` 均相对 `backend/memora/`。先阅读[编码规范](../功能文档/coding-standards.md)、[架构说明](../功能文档/architecture.md)、[安装任务](../decisions/0002-installation-jobs.md)、[共享部署](../decisions/0008-shared-engine.md)、[维护任务](../decisions/0010-maintenance.md)、[平台自升级](../decisions/0011-platform-self-upgrade.md)、[引擎接口](../decisions/0015-knowledge-engine-interface.md)、[锁定版交付](../decisions/0017-pinned-engine-delivery.md)。R4、R5 还需核对 [ADR-0001](../decisions/0001-project-authorization-boundary.md)、[ADR-0004](../decisions/0004-shared-projects.md)、[ADR-0014](../decisions/0014-project-rename-relocation.md) 和 [ADR-0016](../decisions/0016-external-project-changes.md)。

### 2.1 引擎交付现状与本轮差异

| 现状，按修订时的代码核对 | 本轮决策 |
|---|---|
| `environments.py` 的 `PINNED_ENGINE_VERSION` 当前为 `1.1.0`。Docker 预装独立 venv，本机有启动同步，`execute_switch` 已拒绝非锁定目标 | 保留单一版本来源及构建一致性测试。本轮不升 BM、不将 BM 装进平台 Python、不引入新的版本配置 |
| `/admin/engine` 已重定向，但 `Platform.vue` 仍有同步、重试、取消。`api/admin.py` 仍接受管理员 POST，包括不传版本的请求 | 改成只读。旧写请求明确退役。失败重试交给拥有部署权限的人员 |
| `manager.py` 转发 `BasicMemoryRuntime.install_or_upgrade`，内部仍可查发布列表、选最新版、调用 `install_package` 向活动环境安装 | 核对调用者后退出旧写路径。没有证据表明当前 Web 路由调用该方法，不把它描述成已发生的越权 |
| 用户机默认轻量导入，`run_preflight=True` 可对非 bundled 候选做重型沙箱预检。切换、恢复和互斥仍由生产代码使用 | 保留轻量导入、受控切换、恢复点、重型工具和测试。不要把恢复点与重型预检一起裁掉 |
| `/api/admin/update/*` 用于 Memora 自身升级与回滚。共享模型设置、重启、重建索引和项目同步不负责选版 | 保持原权限与功能。平台升级可间接带入新锁定版本，不增加选择 BM 版本的参数。平台回滚不代表引擎数据已回滚 |

### 2.2 执行边界

[历史方案及历次交接](architecture-remediation-plan-r0-r7-history.md)与[锁定版交付记录](pinned-engine-delivery-plan.md)仅供追溯。R2 保持冻结，已有路径、SQLite、目录身份和沙箱 worker 回归继续保留。原 R3 尚未完成的证据按第 6 节处理。本文未列出的旧批次不执行。

保留现有引擎端口和 `manager.py` 的必要转发。不另建通用升级框架，不整体迁移兼容层。项目协调锁、迁移恢复状态机、授权和生命周期留在原处。S0–S3 不改目录清单算法，R4 不拆服务，R5 不改算法。

**全程保留** 单平台进程、唯一运行时和互斥状态，isolated/shared 两模式，服务端 Workspace 解析、显式 Project 归属/状态/权限检查、Agent 隔离及共享撤权。保持现有数据布局、已发布迁移、任务和指针格式、第三方 BM 源码。不得通过删除环境、清空任务、改写指针或直接修改旧数据库来完成精简。

## 3. S0 · 把实际调用链和回归基线固定下来

1. 记录 `git status --short --branch`、`git rev-parse HEAD`、`git diff --stat`、`git diff --cached --stat`。本次整理时原方案尚未跟踪，工作树另有预检、测试、CI 和架构文档修改。以执行当天状态为准。不要重置、覆盖或顺带格式化。
2. 从下列入口查起，列出“入口 → 调用者 → 副作用 → 替代路径 → 对应测试”。补查动态转发、字符串路由、OpenAPI、旧书签、测试夹具与脚本，不仅查静态 import。
3. 先运行第 9 节相关定向测试，记录已有失败。用临时目录复现启动同步、同目标失败后重启不重放、管理员可提交锁定版、正常候选阶段取消。补一个 `await service.start(...)` 后不让出调度机会就 `await service.cancel()` 的服务级样例。此前复审曾观察到任务结束但内存和磁盘仍为 `running`。记录是否仍能复现，不推断线上出现频率。
4. 新增下一可用编号的 ADR 草案，明确取代 ADR-0002、0017 中管理员主动安装、手动重试、取消的条款，保留其他约束。列出 `410` 的客户端影响、部署恢复操作及版本回退限制。S2 完成后才更新为已实施。

```text
rg -n 'install_or_upgrade|install_package\(|install_candidate|ensure_pinned_engine|execute_switch|InstallationService' backend tests scripts
rg -n '/installation|installationSubmitUrl|installationCancelUrl|submitInstall|submitSync|cancelInstallation|Engine\.vue|SharedMaintenance' backend frontend/src frontend/tests tests
rg -n 'PINNED_ENGINE_VERSION|BASIC_MEMORY_VERSION|AUTO_SYNC_ENGINE|BUNDLED_ENGINE_DIR|engine-runtime.json|installation.json' backend tests Dockerfile README.md
```

## 4. S1 · 让部署进程独立完成同步和恢复

### 4.1 唯一写入链

沿用 `cli.py → app.py:lifespan → InstallationService.recover / ensure_pinned_engine → start → _run → engine_switch.execute_switch`。真实 CLI 的默认开关和离线 TestClient 的默认关闭保持不变。保持异步提交，不在 lifespan 中等待 pip 或整次升级。平台数据库版本检查、更新任务恢复与既有关闭清理顺序须逐项回归。

- 在 `application/installations.py` 收拢启动资格判断，普通同步和部署重试共用同一决策。先恢复旧任务，重新读取活动环境与任务状态，再决定是否创建新任务。检查与占用同一资源时保证互斥，避免嵌套获取同一把非重入锁。
- 目标只取 `pinned_engine_version()`，由服务端根据已核实的旧环境决定动作。`start` 在创建任务、写盘或停止进程前拒绝显式非锁定目标，`engine_switch._resolve_target` 保留二次校验。使用已有版本解析规则比较版本，禁止字符串排序和把未知版本当作空环境。
- 旧版来源与本版目标分开处理。当前演练来源为 `1.0.0`、目标为 `1.1.0`。按发版证据明确支持的源版本，不从一次演练推导全部旧版本都支持，也不未经迁移评估直接截断已承诺的升级路径。若需限制来源，用发行代码内的明确规则和反例测试，不做在线目录或可编辑版本表。
- `infrastructure/engines/basic_memory/runtime.py` 的 `install_or_upgrade`、`manager.py` 同名转发、`infrastructure/runtime/packages.py` 的 `install_package` 逐个核对。确认无生产依赖后删除旧原地安装实现及转发。若有必须兼容的外部入口，保留明确拒绝、无副作用的薄壳并说明期限，绝不再向活动解释器 pip install。`packages.releases()` 可继续供工具和直接测试使用，不能参与产品选版。保留候选安装、独立 UUID 环境、缓存、代理、超时和进程回收。
- 迁移 `tests/test_engine_preflight.py` 里直接调用旧安装函数的保护断言到实际候选/切换入口。证明坏指针不会创建 legacy 环境、安装包或覆盖活动版本。不要删掉底层异常用例来消除导入失败。

### 4.2 启动决策表

先处理上方阻断条件。读状态不得触发外网、启动引擎或写盘。普通启动与显式重试都受部署总开关、运行时互斥、指针和恢复约束限制。

| 条件 | 必须发生的行为 |
|---|---|
| 安装状态文件不存在 | 允许继续判断。与损坏、无读权限分开处理 |
| `installation.json` 存在但无法解析、无法读取，或恢复结果不确定 | 本次自动同步与重试都停止，保留原文件并给出脱敏告警。不能将 `recover()` 记录 warning 后的空 `current` 当全新部署 |
| 残留 `running` | 先按原恢复点逻辑恢复或阻断，不重放旧操作。本次启动不接收对该在途任务预填的重试 |
| `maintenance_blocked`、维护标志、恢复失败、指针异常、已装但版本不可识别 | 不提交、不猜测、不覆盖。保持相应拒绝/维护状态，提供部署侧检查指引 |
| 关闭自动同步，或已有安装、索引维护、平台升级等冲突 | 不强制执行，不抢锁，不排后台无限重试。关闭开关不影响必要的中断恢复 |
| 活动版本高于当前锁定版本或来源不受支持 | 不自动降级、不切指针，显示版本不兼容并保留数据。覆盖平台回退后再次启动的场景 |
| 当前已经是目标版本 | 无新任务、无下载。即使历史任务失败或存在重试参数也不重复安装 |
| 同一目标的 `failed`（含旧 `cancelled`）或 `rolled_back`，以及任意 `interrupted` | 普通重启不重放。只有 4.3 明确允许时可启动全新任务 |
| 全新部署缺少环境、已支持旧版需要升级 | 开启同步时仅创建一次锁定版任务。有旧数据时不能仅凭解释器缺失判成首次安装 |

### 4.3 部署人员如何重试

本方案选择一个只读启动参数 `MEMORA_ENGINE_RETRY_JOB_ID`，值为上一次任务 ID。它是新增的部署约定，目前尚未实现。这样可复用现有进程、锁和任务文件，无需增加独立服务、后台权限、持久队列或第二个写进程。

1. 管理员在概览查看状态和任务 ID，交给有主机或容器部署权限的人员。部署人员先处理网络、空间或依赖问题，再通过服务管理器为一次受控重启传入该 ID。总开关关闭时须先按部署策略开启。启动后撤下参数，绝不写入仓库、持久部署文件或应用自身的 `os.environ`。不要求删除 `installation.json`。
2. 通过 `infrastructure.environment.get("ENGINE_RETRY_JOB_ID")` 读取，遵守现有前缀规则。仅在启动决策处消费。不得从请求体、URL、Header、设置页或模型配置读取，不传给 BM 和 pip。ID 只是任务匹配条件，权限来自对部署的控制。
3. 非空值必须准确匹配启动前已落盘的最近终态任务 ID。仅允许 `failed`、`rolled_back`、`interrupted` 且能证明未切换或已完整恢复、无维护、无未决指针。旧任务的 target、action、候选目录、幂等键均不能当新指令。若发行版已变化，重新检查当前来源是否受支持，只能同步当前锁定版本。无法判定安全时拒绝并提示人工恢复。
4. 合格时通过原 `start` 创建新 ID，先原子写入新任务再调度。不能复活旧任务或重复从旧阶段执行。格式错、无对应任务、旧 ID 或不满足条件时不触发额外重试。过期 ID 不得抑制后续正常发版的独立同步判断。新任务失败后旧 ID 不能再触发它。任务写入失败不启动子进程，保留可识别的失败信号。
5. 写入运维手册一条可实操流程，覆盖原生服务与 Docker 临时覆盖参数、如何查 ID、查看新任务及撤下参数。使用占位符，禁止提供绕过维护阻断或删除数据的命令。实测“失败 A → 无参数重启仍 A → 指定 A 创建 B → B 失败后仍传 A 不创建 C → 指定 B 成功 → 再启动无下载”。另测错误 ID、同版本、总开关关闭、损坏快照、旧 `cancelled`、中断恢复和资源竞争。

### 4.4 不可丢失的恢复能力

- 保留 `manager` 与 `BasicMemoryRuntime` 对同一实例的转发、安装占用、索引和平台升级互斥。候选准备期间既有本地笔记读写不被长安装阻塞。进入切换窗口后禁止与恢复快照不一致的写入。
- 保持候选校验、备份核验、停止旧进程、原子指针切换、业务复验、失败恢复并核实旧版、恢复不完整继续维护阻断的顺序。只清理确属本次且未激活的候选，禁止自动清理旧环境、未知目录与恢复点。恢复必须核对指针、解释器、配置、数据库、笔记、附件及项目映射。
- 单测区分无指针 legacy、managed、bundled、旧 JSON 缺省 source、内置环境缺失和非法指针。特别核对 `_bundled_selection_for_pointer` 可把新镜像内置版本直接解析为活动版的情况，以及旧卷无指针但已有数据的情况。不能仅因解析结果等于锁定版就证明已做恢复点或升级复验。用临时卷验证。若旧环境随镜像消失而无可核验恢复路径，阻断该升级组合发布，提供卷备份和旧镜像恢复说明，不假造旧解释器。
- PostgreSQL 首次建库和已有数据的跨版本切换分开验收。无可验证恢复点时保留 `recovery_point_unavailable` 等失败保护。不能因没有本地 `memory.db` 就认定已有 PostgreSQL 部署为空。该组合不在本轮新增自动快照支持范围。
- 取消分两层处理。S1 复现后记录 `queued` 立即取消的结果。S1 不单独发布，不为即将移除的用户取消分支扩建状态机。S2 移除 Web 取消后，将此回归迁成“旧请求无效，运行中任务不变”和“首次调度前关停，重启能识别中断且不重放”。如果仍保留内部主动取消调用，必须修复原问题，核对同一任务的完成时间、内存、落盘和同键回放。若无调用，删除用户取消分支，保留旧 `failed/cancelled` 记录的读取、`close()` 关停、子进程终止回收与切换中断恢复。关停不应被误报为用户主动取消。

## 5. S2 · 一次完成后台只读和兼容迁移

### 5.1 先迁移依赖写接口的测试

- `tests/test_live_engine_upgrade.py:check_switch_drill` 当前建立旧版笔记后 POST `/api/installation/upgrade`。改为旧版准备阶段禁止自动提前切换。先确认 `synced=true`、旧版原文可读、原笔记可检索，记录文件摘要、附件、项目 ID、路径与映射。随后在同一临时部署按生产启动决策触发同步。推荐关闭第一段 TestClient 并再次进入同一临时应用的 lifespan，第二段显式开启自动同步，复用认证或重新登录。若测试设施不支持两段 lifespan，可在应用事件循环调用 `ensure_pinned_engine`，另补真实 lifespan 触发用例。不得开放专属测试 HTTP 后门。
- 失败注入在第二段同步前就绪。记录注入函数确实执行，检查 GET `/api/installation/job` 的 `no-store`、任务 ID、终态和版本，不误读上次任务。保留原有笔记、附件、配置、数据库、映射、环境和维护断言。候选使用复制好的真实 BM 时明确报告跳过了联网安装。
- `_wait_search` 在升级前、成功后、恢复后三处复用。对指定项目的 indexed 查询，在同一条命中中核对 `project_id`、`path=周报/本周.md` 和实际正文摘要字段中的 `orchidupgrade`。先核实响应契约。若接口不保证返回命中摘要，改用该条结果的 ID/路径读取正文并验证标记。任一外项目命中直接失败。只有其他路径时在原有时限内继续等待。补“标记和路径分属两条”“先返回别条后出现目标”“混入外项目”反例。避免用整段 `response.text` 证明匹配。
- `tests/test_app.py` 中原来依赖 POST 建任务的幂等、互斥、运行中读写、故障、重启、查询权限测试，改由服务或 lifespan 准备任务后继续检查原保护。保留真实 HTTP 拒绝测试。逐条记录原断言迁往何处，不得把正向业务测试全换成“接口已关闭”。

### 5.2 后端契约

以下是本轮**目标契约**。由 `api/admin.py` 实施，旧写接口的成功响应将不再兼容。S1 不提前修改对外状态码。

| 接口 | S2 行为 |
|---|---|
| `POST /api/installation/install`、`/api/installation/upgrade`、`/api/installation/cancel` | 三个固定旧路径共用拒绝处理，未登录 401、普通成员 403、管理员 410，禁止缓存。返回固定说明“引擎随平台版本交付，请联系部署维护人员。”不再解析版本或幂等键，不访问任务服务，不暴露是否存在任务。可从新 OpenAPI 隐藏 |
| `GET /api/installation/job`、`/api/installation`、`/api/installation/local` | 保留管理员只读、原响应结构和 `no-store`。目录兼容字段只表达锁定版本，禁止访问 PyPI |
| `GET /api/admin/overview`、`/api/admin/engine/status`、`/api/admin/engine/compatibility` | 保留诊断与历史只读能力。概览从已有任务读取 ID 和状态，去掉推荐选版、在线切换等误导文案。必要时仅增量返回脱敏原因码 |
| `/api/admin/engine/setup`、`/api/admin/engine/vector-job`、`/api/admin/engine/restart` | 保留共享模式配置与维护权限、互斥和进度，不能承载版本操作。isolated 下保持原有拒绝语义 |
| `/api/admin/update/*`、项目级同步和个人维护 | 保持原授权、互斥与 API 语义，不把平台自身升级、项目重新索引误删 |

去掉能继续分派安装动作的动态 `/installation/{action}`。旧路径逐一测试无参数、锁定版、其他版本、错误版本、Header/查询幂等键、重复请求、正在安装和维护阻断。Agent 凭证不能获得管理员权限。断言服务启动和取消调用次数为零，既有任务 ID/状态、活动指针、候选目录与锁均不变。只看 OpenAPI 或按钮不可见不足以验收。

### 5.3 前端和手册

1. `frontend/src/admin/Platform.vue` 只呈现当前版本、锁定版本、来源、同步进度、失败/维护原因、任务 ID 和下一步提示。删除同步/重试安装/取消按钮及确认框。失败时提示联系部署人员，阻断时提示保留恢复现场。不得提供“强制继续”。保留 `/admin/engine → /admin` 及 `/admin/engine/settings`。
2. 核实 `admin/Engine.vue` 已无生产挂载后移除该旧选版页。清理 `installation.ts` 中的 `submitInstall`、`submitSync`、`cancelInstallation`、仅写操作所需的 pendingKey 和提交态，删除 `api/client.ts` 对应 URL 构造及不再消费的类型。**不要删除 `updates.ts` 和 `admin/Update.vue` 中平台升级的同名函数。**
3. 保留 `App.vue`、`installation.ts`、`InstallProgress.vue` 的管理员轮询、刷新恢复、超时重连、切账号清空、迟到响应丢弃及终态刷新。将网络“立即重试”明确写成“重新获取状态”，只发 GET。核对 `engineStatus.ts`、后端 warning、历史任务 guidance，不能继续提示选最新版或在后台重新提交。
4. 调整 `SharedMaintenance.vue` 对 `submitting` 的导入和禁用条件，保留运行中、维护中及自身任务冲突保护。检查 `workspace/Sync.vue` 的 `installing` 消费。成员不得为此轮询管理员接口，实际互斥由服务端决定。
5. 把 `frontend/tests/engine.test.ts`、`installation.test.ts`、`navigation.test.ts` 中旧选版测试映射为只读展示、无写请求、旧书签、网络错误、登出换号、维护互斥、平台升级仍可用等回归。请求统一经 `src/api/client.ts`。新增可自动判断的约束时在现有检查中补正例和违规反例，避免仅靠全局关键词禁止业务维护。
6. 同步 README、部署手册、架构说明、受影响的架构图、ADR 和旧客户端迁移说明。注明需随 wheel 更新前端，旧客户端收到 410 后应刷新且停止重试。历史决策加取代说明，保留原验证记录。不得覆盖用户正在修改的图文。

## 6. S3 · 把验收集中在承诺支持的交付路径

### 6.1 按风险安排验证

| 何时 | 最小证据 | 未通过如何处理 |
|---|---|---|
| S1 交接前 | 决策表、启动开关、一次性重试、旧任务恢复、占用冲突、候选清理、坏指针和同版本无下载。用临时真实服务进程验证启动、失败后重启和状态读取 | 可用受控故障制造安装失败，明确替身边界。未验证独立恢复时不得撤掉旧入口 |
| S2 交接前 | 旧 POST 权限矩阵与无副作用，前后端门禁。真实浏览器登录管理员，访问旧书签、刷新、断网再恢复、切普通用户，检查网络没有安装写请求，核对共享维护、平台升级页面和个人同步 | 接口仍能写、状态串号、恢复指引断链、维护功能破坏均阻断。Vitest 不能代替浏览器 |
| 首次按新方式发布、变更锁定版或改动切换/恢复链 | 当前明确支持的源 → 目标，SQLite × isolated/shared，真实 BM 各一次成功和故障回滚。核对升级前、成功后、回滚后原笔记和搜索。改预检、worker、BM 版本时再跑两模式重型预检 | 前置同步失败记“未进入切换”，未进入注入记“回滚未验证”。任何承诺路径缺证据，不放行该路径 |
| 支持本机安装或容器发布 | Windows/Linux 各自真实空根安装、同版重启、错误后重试；真实 Docker 构建、匹配内置版离线启动、持久卷重启、旧卷换镜像、旧容器升级平台 wheel。验证前后指针和下载次数 | 复制预装 venv 不能替代联网安装。未实测不得承诺该环境零下载、可自动升级或可回滚 |
| 发布支持 PostgreSQL 的版本 | 可丢弃库迁移、首次建库和失败恢复。已有库无有效恢复点时核实拒绝有迁移风险的切换 | 不能拿 SQLite 结果或首次建库证明跨版 PG 恢复 |
| 最终发布候选 | 同一提交的 Linux `quality-gate` 与 Windows `quality-gate-windows` 实际结果及对应产物，单列各平台跳过项 | 未推送或无 CI 结果记未验证，不擅自改分支保护、推送或发布 |

共享向量、Agent 业务矩阵、目录重新关联冷/热启动诊断沿用原 R3 未结清单。未触及相应链路时不作为每次文档或页面调整的重复前提。若改到相关锁、进程、索引或存储，补跑对应组合。放行声明中保留未验证的支持范围。禁止删除现有 opt-in 用例或缩减全量离线门禁。

### 6.2 已知验证缺口（历史基线注记）

- **历史基线（S1 时期）**：早期复审在 Windows、临时 SQLite、复制的真实 BM 1.0.0 → 1.1.0 环境中，两个模式的切换成功及切换后原笔记检索通过；两次回滚演练均在旧版 `synced=false` 停止，尚未进入故障注入。最近一次完整门禁重跑因暂停被终止。以上均不算 S1–S3 实测。
- **当前状态（S3–S3.3 已更新）**：Windows × 临时 SQLite × 独立复制 BM 1.0.0 → 1.1.0 的四组组合（`shared`/`isolated` × 成功/故障回滚）已在 S3、S3.1、S3.2、S3.3 连续通过，S3.3 独立复审亦通过 `shared` 故障回滚与 34/34 外部复核。产品联网安装、PostgreSQL、Docker、真实 Linux、远端 CI 及持续磁盘不可写/突然断电等场景仍未覆盖。
- 复跑先检查两套解释器可执行且版本、依赖正确。Windows 用短临时根，避免深层 venv 复制路径超限。大规模环境复制、真实 BM 与前端冷启动测试串行运行。遇到 `synced=false`，记录阶段、耗时、脱敏错误码、进程退出状态和是否达到故障注入点，先单独定位，不靠放宽超时、忽略同步失败或反复重跑消除红灯。

## 7. R4 · 先量出保存成本，再决定是否优化

### R4a · 建立基线，暂不改生产代码

从 `api/notes.py` 的创建和更新、`application/agent_memory.py` 的创建、更新和删除追到 `ProjectService.refresh_ownership_evidence`。该方法等待 `asyncio.to_thread(directory_manifest, root)`，在线索引匹配后还可能复扫。旧记录只测过清单函数，不能用来宣称当前接口耗时或优化幅度。

1. 增加可重复运行的 `scripts/benchmark_project_evidence.py`。只在脚本新建的临时根和库中生成合成项目，隔离部署配置，不接收任意业务目录。准备与清理不计时。默认离线，真实 BM 单独显式启用。
2. 测 100、1,000、3,000 篇各 4 KiB 的项目，含中文和多层目录。每轮实际修改一篇笔记，使用最新摘要。分测清单本身、人类更新、Agent 写入、同项目竞争与同 Workspace 不同项目写入。先测离线，再测已绑定且索引空闲的在线路径，标清真实引擎与替身。
3. 记录操作系统、文件系统、提交、样本数、请求总耗时、清单次数与耗时、文件读取量、锁等待和持有时间、索引等待。冷启动单列，同机同数据预热后至少测 5 次取中位数，不与大规模复制或其他重负载并行。只输出聚合结果，不记录正文、路径和凭据。
4. 交接时回答“耗时随什么增长”“扫描占用多少请求时间”“竞争写入是否受影响”。若瓶颈在引擎或数据库、扫描影响不明显，或差异落在波动范围内，**保留基准，记录结论，跳过 R4b，进入 R5**。未取得的真实引擎证据单列。

### R4b · 仅在扫描是主要瓶颈时执行

改动限定在 `infrastructure/project_storage.py:directory_manifest` 及相应测试。先在同一临时树上记录旧实现的清单和异常行为，再减少单次遍历中可证明冗余的路径处理或元数据查询。`os.walk` 本身已用 `scandir`，更换 API 不能算性能证据。

| 验收项 | 必须证明 |
|---|---|
| 清单兼容 | 同根、同内容的序列化结果逐字节相同。保留根设备号与文件标识、目录和文件顺序、相对路径、大小及完整 SHA-256。覆盖 Unicode、空目录、空文件和大附件 |
| 失败保护 | 链接、Windows 联接点、读取失败、扫描中替换根目录均不得产生可信的部分清单。保留开始和结束时的独立身份检查。只替换目录身份、只改变内容、同大小同 mtime 改内容均有反例 |
| 归属时机 | 保留离线写入、已有待验记录、索引改写、重新关联和恢复各自的复核点。不得合并跨时刻复扫、凭时间戳跳过内容读取、让普通读取刷新归属或接受未知外部写入 |
| 收益 | 用 R4a 同机同数据复测。报告请求与扫描中位数、锁等待和样本波动。大项目保存或竞争等待应有可复现改善，小项目无稳定退化。无收益或保护不等价则撤回本批实现，保留测量和测试 |

本轮不引入增量缓存、后台复核队列、异步提交或持久化格式变更。若全量读取仍是主要成本，记录剩余限制即可。

## 8. R5 · 精简 ProjectService 的职责

保留 `application/projects.py` 和 `ProjectService` 作为公开入口。只在 `application/project_services/` 下分离归属、登记、同步三项职责。保持原构造方式、公开签名、异常身份、返回值、事务边界与锁顺序。先写行为测试，每一步通过再继续。

| 子批次 | 具体修改 | 完成标准 |
|---|---|---|
| R5a · 类型与依赖 | 盘点 `api/dependencies.py`、`app.py`、Agent、索引、搜索、启动回调和测试替身。核对 `application/ports/engine.py` 的 `KnowledgeEngine`，收紧构造参数和属性 `engine` 的类型，保留构造时允许传入 `None` 的语义。实际替身只实现部分能力时用最小 Protocol | 保留默认引擎装配和显式注入，验证真实适配器与测试替身。此步不搬业务逻辑，不靠 `Any` 或批量忽略消除报错 |
| R5c · 归属证据 | 先把 `_manifest_files`、`_index_checkpoint_matches` 的纯逻辑移入 `ownership.py`，再分离证据刷新、检查点确认和待验复核。原入口委托同一实现 | 复用 R4 基准与特征测试。前后清单次数不增加，旧待验状态、根身份和版本复查保持一致。外部目录消失不会被重新创建 |
| R5d · 登记与同步 | 先分离 `publication.py` 的登记集合与发布，再分离 `synchronization.py` 的登记校验和同步重试。为启动提供用途明确的公开方法，替换 `publish_before_start` 在 shared 和 isolated 两处分支对 `projects._publish_all` 的调用 | API 层不再访问该私有方法。保留 `publication_include` 范围、未决迁移阻断、发布失败拒启和 `engine_start_safe` 复验。shared 保留空 main 与合法项目集合，isolated 只发布对应 Workspace |

**共用状态**　沿用同一组 session factory、引擎、实例锁、Workspace 锁、项目门和发布上下文。按需传入窄依赖，不给每个模块创建新的 ProjectService、锁表或运行时，不引入双向导入。迁移测试 patch 时确认命中新调用点。把“启动钩子不再访问私有发布方法”纳入现有架构检查并补违规反例。

**行为验收**　双用户同路径、显式无效 ID 不回落、双 Agent 私有隔离和共享撤权继续通过。覆盖写入与同步竞争、取消后锁释放、恢复中普通启动被拒、缺失目录保持缺失、不同模式的登记与搜索归属。用真实 BM 在两个模式各验证启动、同步、原笔记检索及改名重新关联。若新模块改变锁归属、事务提交时机、映射或恢复结果，撤回对应小步，先恢复原行为。

**结束条件**　交付 R4 的测量与取舍、R5 的调用变化及验证结果，确认第 6 节受影响的路径已复验，按第 9 节列出残余风险和发布限制。到此结束本轮架构整改，恢复产品功能开发。不以文件行数、拆分数量或继续抽象作为验收目标。

## 9. 验证命令与交接模板

按仓库要求使用 Python 3.13、Node.js 24、pnpm 11.25.0 和独立虚拟环境。先隔离已有部署变量、凭据及测试开关。测试解释器必须指向当前仓库 `backend`，环境仅对子进程或当前临时测试会话有效。首次独立环境先运行 `python scripts/check.py --install`。日常命令如下，按批次运行对应定向项，每个代码交付批次最后运行完整门禁。定向 Python 命令的路径可在临时 PowerShell 中用 `$env:PYTHONPATH = (Resolve-Path ./backend).Path` 设置，Linux 用 `export PYTHONPATH="$PWD/backend"`。

**S0–S3 定向检查**

```text
python -m unittest -v tests.test_pinned_engine tests.test_installations tests.test_engine_switch
python -m unittest -v tests.test_engine_preflight tests.test_updates tests.test_architecture
python -m unittest -v tests.test_app tests.test_shared_engine tests.test_fresh_install_drill
pnpm --dir frontend exec vitest run tests/engine.test.ts tests/installation.test.ts tests/navigation.test.ts
```

**R4、R5 定向检查**　基准命令在 R4a 建好脚本后执行。若跳过 R4b，在 R5c 搬迁前补齐清单兼容和拒绝路径的特征测试。

```text
python scripts/benchmark_project_evidence.py
python -m unittest -v tests.test_project_relocation tests.test_external_project_changes tests.test_concurrency tests.test_config_publication
python -m unittest -v tests.test_architecture tests.test_engine_contract tests.test_engine_isolation tests.test_scoped_search
python -m unittest -v tests.test_app tests.test_shared_engine tests.test_index_jobs
```

**每批代码交付**

```text
python scripts/check.py
git diff --check
git diff --cached --check
```

**真实集成按受影响路径选择**　R4b、R5c、R5d 重点复验运行时、目录与登记。涉及升级恢复的改动按第 6 节加测切换与回滚。真实 BM 仅显式启用。`MEMORA_TEST_RUNTIME_ROOT` 指向独立候选数据根，内含目标环境。`MEMORA_TEST_ENGINE_SOURCE_ROOT` 指向独立旧版环境目录本身。两者都不能使用现有业务部署。每组独立进程、临时数据库和临时数据根，未设置或跳过须单列。PostgreSQL 仅使用专门可丢弃的 `MEMORA_TEST_POSTGRES_URL`、`MEMORA_TEST_SETUP_POSTGRES_URL`。不要将含凭据的命令写入交接记录。

```text
python -m unittest -v tests.test_live_runtime
python -m unittest -v tests.test_relocation_live tests.test_external_project_changes
python -m unittest -v tests.test_live_engine_upgrade.LiveEngineSwitchTests
python -m unittest -v tests.test_live_engine_upgrade.LiveEnginePreflightTests
python -m unittest -v tests.test_migrations tests.test_initialization
```

**停止条件与回退**　发现错误项目命中、锁分裂、启动重放、后台可变更版本、活动环境被原地覆盖、维护被误解除或恢复不完整，停止受影响路径交付。仅撤回本批实现，保留用户改动与回归证据。S2 的前后端须成套回退，回退后若旧写接口重新开放，明确告知维护者并限制该版对外使用。涉及已经切换的数据须按恢复点和备份处理，Git 回退或平台 wheel 回退均不能代替数据恢复。

每批在本文末尾追加交接，历史方案保持原样。不要把下面的空模板直接标为已完成。

```text
批次、日期、基线与验证 HEAD、未提交差异范围
本批结论    完成 / 部分完成 / 阻断，是否满足下一批条件
实际入口    调用链变化、保留行为、原回归迁移去向
性能        R4、R5 填样本规模、扫描次数、请求中位数、锁等待及保留或撤回依据
数据与恢复  任务 ID 关系、前后版本、指针、恢复阶段、项目映射与合成数据核对
验证        环境、命令、退出码、通过 / 失败 / 报错 / 跳过及原因
真实证据    操作系统 × 部署 × BM 源和目标 × 数据库 × 模式，替身边界
未验证      缺少的证据、不能声明支持的路径、仍需处理的风险
回退        哪些代码可成套撤回、是否需要数据恢复
下一步      下一批及第一条验证命令，R5d 后记录结项范围和未验证项
```

### 交接记录 · 2026-12-26 · 第一轮 S0–S1（2026-12-29 S1.1 补修更新）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：第一轮 S0（调用链与基线固定）+ S1（部署进程独立同步与一次性部署重试）
  日期：2026-12-26
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）；未提交工作树包含既有
        .github/workflows/quality.yml、engine_preflight.py、preflight.py、architecture*.html、
        test_app.py、test_live_engine_upgrade.py、test_project_relocation.py 及任务计划文档改动，全部保留未覆盖。
  本批新增/改动：backend/memora/{api/admin.py, app.py 未改, application/installations.py,
        application/engine_switch.py, infrastructure/engines/basic_memory/runtime.py,
        infrastructure/runtime/{environments.py, packages.py}, manager.py}、compose.yaml、README.md、
        docs/decisions/0018-deployment-owned-engine-sync.md、tests/{test_pinned_engine.py,
        test_installations.py, test_engine_switch.py, test_engine_preflight.py}；未提交、未推送、未发布。

本批结论
  部分完成：S0 可保留；S1 经独立复审未通过，已完成 S1.1 小范围补修并等待下一轮复审，当前不满足进入 S2 的条件；
  S1/S1.1 未单独发布，Web 写入口（POST /api/installation/install|upgrade|cancel）继续保留原行为，未提前关闭；
  S2、R4、R5 未执行。

实际入口
  写入链有两条，均经 InstallationService.start → _run → engine_switch.execute_switch：
    - 启动进程（自动同步/部署重试）：cli.py → app.py:lifespan（真实 CLI set_auto_sync_default(True)）→
      InstallationService.recover → ensure_pinned_engine → start；
    - 旧 Web 写入口（S1 保留、S2 退役）：POST /api/installation/{install,upgrade} → start（管理员），
      POST /api/installation/cancel → cancel。启动资格与部署重试参数只作用于启动进程路径；
      execute_switch 的锁定目标、降级防护与恢复点检查对两条路径共同生效。
  普通同步与部署重试共用 ensure_pinned_engine 单一决策：服务先读取 installation.json 状态
    （absent/ok/unreadable 区分），再读取环境状态与任务状态，最后才决定并调用 start（start 内部
    互斥锁与 claim_install，不在决策阶段嵌套持有同一把锁）。
  调度：lifespan 只 await ensure_pinned_engine（其内部创建后台 task 并立即返回），不等待 pip 或
    整次升级；平台数据库版本检查、UpdateService.recover、关闭顺序未改变并由既有 test_app 覆盖。
  入口清单：
    - POST /api/installation/{install,upgrade}（S1 保留）：version 由 admin 与 service.start 双重
      校验锁定版本；显式非锁定目标在写盘/建任务前被 InstallationTargetLocked 拒绝（422）；未传/None
      归一到 pinned_engine_version()；动作由 ensure 按活动旧环境与既有引擎数据决定。
    - POST /api/installation/cancel（S1 保留，S2 退役）：queued/candidate_install 可取消；修复
      “start 后不让出调度即 cancel”竞态：任务协程未启动时由 cancel 补写 failed/cancelled 终态并落盘；
      cancel 持有服务锁直到旧任务终态落盘（防止后继任务被覆盖并返回旧任务自身快照）；
      close() 先清除取消标记，关停记为 interrupted 而非用户取消。
    - GET /api/installation、/installation/job、/installation/local、/admin/overview、
      /admin/engine/status、/admin/engine/compatibility：只读、管理员权限、no-store、不访问外网；
      environment_status 增量返回 pointer_version、version_incompatible 与高版本告警；持久指针或活动
      版本高于锁定时拒绝自动同步、显式重试与切换降级。
    - 旧原地安装路径：BasicMemoryRuntime.install_or_upgrade、manager 同名转发、packages.install_package
      经全仓 grep（backend/tests/scripts）核对无生产调用者后删除；packages.releases() 保留给工具与
      直接单测，不参与产品选版。坏指针保护断言从旧 install_package 迁移到 execute_switch 实际切换
      入口，并补充“坏指针不创建 legacy 环境、不创建候选目录”。
    - 恢复与互斥：候选安装/切换/恢复点/回滚/维护阻断顺序和 manager↔BasicMemoryRuntime 单实例转发
      保持不变；首次安装判定改用可验证证据：无持久指针、无活动旧环境、无本地 SQLite 数据库文件；
      PostgreSQL 另需向导建库日志 engine-provision.json 证明（target 与 deployment.json 的 PG 平台地址
      一致、name 符合 memora_<32hex>、oid 为正整数），cli.py 不再启动时提前删除，首次引擎切换成功后
      由 engine_switch 删除；缺少证明、已有旧指针/旧解释器/本地数据库时按升级处理并继续走恢复点路径，
      PostgreSQL 无本地可验证快照时仍以 recovery_point_unavailable 拒绝。
    - 前端写入口在 S1 未改动（S2 迁移）：Platform.vue 仍有同步/重试/取消，Engine.vue 仍无路由挂载，
      installation.ts 仍导出 submitInstall/submitSync/cancelInstallation；S2 将成套替换为只读展示。

性能
  本批为正确性与交付边界整改，未执行 R4/R5 基准；无性能声明。

数据与恢复
  任务文件格式未变更（仍为 installation.json）；指针格式未变更（engine-runtime.json）；
  恢复点/阶段/幂等键语义保持不变。新增只读启动参数 MEMORA_ENGINE_RETRY_JOB_ID：
    - 经 infrastructure.environment.get("ENGINE_RETRY_JOB_ID") 读取，仅启动决策消费；不写 os.environ、
      仓库或持久部署文件。
    - 必须精确匹配启动前最近终态任务 ID（规范 UUID），且状态为 failed/rolled_back/interrupted，
      pointer_switched=False、maintenance=False、candidate_environment_id=None、
      recovery.status ∈ {not_required, restored}；否则忽略并记录脱敏告警。
    - 通过时由原 start 创建全新任务 ID 与新幂等键（deploy-retry:<旧ID>:<hex>），重新读取活动环境
      并只同步当前锁定版本；旧任务 target/action/候选目录/幂等键不复用。B 失败后旧 A ID 不再触发；
      成功到达锁定版本后无参数/重试参数重启均不再下载。
  合成临时数据核对：test_installations.AutoSyncTests 覆盖全新安装、旧版升级、旧数据无解释器按
    upgrade、损坏/不可读快照阻断且保留原文件、高版本不降级、未知已装版本不当作空环境、维护阻断、
    资源竞争、写入失败不启动子进程、重试全周期（A 失败 → 无参数仍 A → 指定 A 创建 B → B 失败后
    旧 A 无效 → 指定 B 成功 → 重启无下载）、错误 ID、同版本、总开关关闭、旧 cancelled 与中断重试。
  S1.1 补修（对应 S0-S1-review.md P1-1/P1-2/P1-3、P2-1/P2-2/P2-3）：
    - P1-1：environment_status 保留 pointer_version 与 version_incompatible；持久 bundled 指针版本高于
      pin 且镜像内置更低或缺失时，状态为不兼容/禁止同步且不宣称旧解释器可运行，自动同步与显式重试
      均不建任务、不改指针；等于或低于 pin 的合法缺失恢复仍按原规则尝试同步。engine_switch 在候选
      安装前与写指针前均检查降级（managed/legacy/bundled 与决策后指针变化），命中报 version_incompatible。
    - P1-2：新增 first_install_proof（engine-provision.json 生命周期如上）；SQLite 以本地 memory.db
      判定已有数据，登记条目不再单独作为已有引擎数据；PG 无证明/有旧指针/有旧环境/有本地数据库时
      继续走恢复点并拒绝无快照切换。真实向导 proof 正例（含有无登记条目）与无 proof、旧指针、旧环境、
      手工 PG 配置反例均有正式测试。
    - P1-3：recover 在改写前记录本次启动读到的终态可重试 ID；原始 running 恢复为 interrupted 后本次
      启动不生成资格，下一次新服务实例重新读盘后才能显式重试。候选清理失败保留 candidate_environment_id
      与未决标志，终态写入失败保留未决标志，均禁止重试；过期/无效 ID 不影响后续正常发版同步。
    - P2-1：cancel 在同一服务锁内等待任务收尾、补写终态并返回旧任务快照，并发 start 在取消完成前被阻塞；
      内存、磁盘、响应与锁归属一致。
    - P2-2：轻量导入探针显式传入最小兼容环境（剔除 MEMORA_/BMP_、两种前缀 ENGINE_RETRY_JOB_ID 与
      凭据类变量），保留 30 秒超时与进程回收；pip/venv 子进程同样过滤重试参数，不修改父进程环境。
    - P2-3：README 明确任务 ID 从管理员只读 GET /api/installation/job 的 id 获取（界面展示归 S2），
      原生/Docker 撤下参数须等待新任务安全到达终态并重建实例；本交接改为部分完成并更正计数口径。
  S0 复现：修复前 start 后不调度直接 cancel，内存与 installation.json 均保持 status=running/stage=queued；
    修复后为 status=failed/error=cancelled/failed_stage=queued/finished_at 非空，磁盘可恢复一致，
    同幂等键回放返回同一终态任务且不启动新任务；关停与首次调度前关停均恢复为 interrupted。
  版本边界：bundled 指针在新镜像内置版本等于锁定且 >= pointer.version 时直接解析为活动版本，
    不创建恢复点/不重跑升级复验（临时卷测试锁定该行为，未假造旧解释器）；若旧内置环境随镜像消失
    且无可核验恢复路径，需发布说明卷备份与旧镜像恢复，不宣称可自动回滚。已有较低来源版本允许
    尝试同步到锁定版，不能据此宣称任意旧版本已验证或全部支持。

验证
  环境：Windows（本机工作树），Python 3.13.12（.venv），Node v24.22.3，pnpm 12.30.1（corepack），
    全部使用临时数据根/临时 SQLite 与合成笔记；未触碰用户真实数据。
  S0 基线（改动前）：
    - python -m unittest tests.test_pinned_engine tests.test_installations tests.test_engine_switch
      → 总计 83，通过 82，跳过 1，失败 0，错误 0。
    - python -m unittest tests.test_engine_preflight tests.test_updates tests.test_architecture
      → 总计 109，通过 105，跳过 4，失败 0，错误 0。
    - python -m unittest tests.test_app tests.test_shared_engine tests.test_fresh_install_drill
      → 总计 74，通过 72，跳过 2，失败 0，错误 0。
    - 前端三文件 vitest：并行于重负载 Python 测试时 navigation.test.ts 出现 1 次 5s 既有超时；
      串行复跑 3 文件 38 通过；未放宽超时，列为既有稳定性观测。
  S1 定向（改动后）：
    - S1.1：python -m unittest tests.test_pinned_engine tests.test_installations tests.test_engine_switch
      tests.test_engine_preflight → 总计 199，通过 194，跳过 5，失败 0，错误 0。
    - S1.1：python -m unittest tests.test_updates tests.test_architecture tests.test_manager
      tests.test_shared_engine tests.test_fresh_install_drill → 总计 60，通过 59，跳过 1，失败 0，错误 0。
    - S1.1：python -m unittest tests.test_app（单独串行）→ 总计 53，通过 52，跳过 1，失败 0，错误 0。
    - S1.1：前端三文件 vitest 串行 → 总计 38，通过 38；完整前端 vitest → 总计 80，通过 80。
    - ruff check / ruff format --check（backend compat tests scripts）→ 通过；git diff --check → 退出码 0。
    - 一次组合串行运行中 StreamableMCPTests.test_private_tools 出现服务启动超时（既有稳定性观测），
      单独及后两次完整门禁通过；未放宽任何超时或跳过测试。
  外部复核脚本（外部目录，未拷入仓库）：
    - review_s1.py → 总计 7，通过 6，失败 1，跳过 0，退出码 1。唯一失败 test_wizard_shared_pg_first_install
      为合成 PG 布局且未写 engine-provision.json 证明；按复审 P1-2“同样配置缺乏首次部署证明继续拒绝、
      不要为合成用例放宽”现被安全拒绝（action=upgrade, recovery_point_unavailable）。真实 proof 正例与
      无 proof/旧指针/旧环境反例已由正式测试覆盖（见 S1.1 补修）。
    - review_s1_cli.py → 退出码 0；五次真实 CLI 进程启动结果：initial failed(incompatible)、normal 同 A、
      retry A 创建 B failed、expired A 保持 B、预填 running ID 同 ID 恢复为 interrupted；PIP_NO_INDEX=1，
      未联网安装 BM。
  完整门禁（每批交付，S1.1 最终）：
    - .venv\Scripts\python.exe scripts\check.py → 退出码 0
      前端 lint / format:check / vitest（11 文件 80 测试）/ vite build 通过；
      ruff check / ruff format --check 通过；
      unittest discover -s tests → 总计 552，通过 520，跳过 32，失败 0，错误 0（跳过项为显式 opt-in 或平台条件项）。
  规范审计修正（同批代码，已随最终门禁复验）：
    - 引擎数据探测的同步文件读取改经 asyncio.to_thread，避免阻塞事件循环；
      pip/venv 子进程环境剔除 MEMORA_ENGINE_RETRY_JOB_ID 与 BMP_ 前缀（BM 进程继续使用白名单），
      并补子进程环境回归。
    - 前端 EngineEnvironmentStatus 契约与测试夹具补 version_incompatible，保持 API 类型同步；
      启动时读取环境状态异常改为脱敏告警并跳过自动同步；架构说明与 README 同步本批行为。

真实证据
  本批未运行真实 Basic Memory、真实 Docker 构建、Linux/GitHub Actions 或真实 PostgreSQL 实测；
  全部为 Windows 本机离线合成数据与替身：临时目录/临时 SQLite；合成 shared PG 配置使用真实
  BasicMemoryConfigStore 写入器与真实 engine-provision.json 格式（无 PG 连接）；导入探针使用真实
  Python 子进程导入临时合成模块；外部 CLI 脚本使用真实回环服务进程、临时 SQLite 与禁用 pip 在线索引。
  没有真实 BM 版本切换、真实 Docker 旧卷回退或真实 PG 首次建库证据。

未验证
  - 未执行真实 BM 1.0.0 → 1.1.0 isolated/shared 切换与回滚（需 MEMORA_TEST_RUNTIME_ROOT /
    MEMORA_TEST_ENGINE_SOURCE_ROOT，本批未设置）；历史复审证据不属于本批代码。
  - 未执行真实 Docker 构建、容器启动、旧卷换镜像、旧容器升级 wheel；未执行 Linux quality-gate 与
    Windows workflow；未执行 PostgreSQL 真实迁移/首次建库。
  - 未执行真实浏览器验证；S2 前端只读化与 410 契约尚未实施。
  - 未验证真实网络/镜像下的部署重试人工流程（仅单测覆盖环境变量解析、任务匹配与状态矩阵）。
  - 未验证真实 PostgreSQL 向导建库全链路（需可丢弃 PG 实例；MEMORA_TEST_SETUP_POSTGRES_URL 未设置，
    相关用例按显式 opt-in 跳过）；旧版本若已提前删除 engine-provision.json 且尚未完成首次安装的 PG
    部署无法自动证明空库，需人工核对处理。
  - 未验证真实 bundled 旧镜像回退（Docker）与任意旧来源版本兼容性；仅验证当前锁定版本与有限合成源。

回退
  可成套撤回本批后端改动（installations.py、engine_switch.py、runtime.py、environments.py、
    packages.py、manager.py、api/admin.py、project_storage.py、infrastructure/db/initialization.py、
    cli.py、compose.yaml、README.md、ADR-0018 草案、architecture.md、前端 contracts/Platform/engineStatus
    及对应测试）；cli.py 不再提前删除 engine-provision.json 的时序变化一并撤回；
  不涉及数据库迁移、不修改 installation.json / engine-runtime.json 持久格式，回退无需数据恢复。
  已删除的旧原地安装实现不会因 Git 回退之外的方式恢复；未发布过 S1 版本。

下一步
  等待 S1.1 补修的下一轮复审，验收通过前不进入 S2；复审通过后再迁移 tests/test_live_engine_upgrade.py 与 tests/test_app.py
  依赖写请求的准备流程，随后将 POST /api/installation/install|upgrade|cancel 统一改为 410（隐藏
  OpenAPI 动态路由），移除前端 Engine.vue 与写操作状态，Platform.vue 改为只读并更新手册/架构图/ADR-0018
  状态。第一条验证命令建议：
   python -m unittest -v tests.test_pinned_engine tests.test_installations tests.test_engine_switch tests.test_engine_preflight
```

### 交接记录 · 2026-12-26 · 第二轮复审后 S1.2 补修

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S1.2 小范围补修（仅处理第二轮复审的 2 项 P1 与 2 项 P2，保持 S1 边界）
  日期：2026-12-26（工作树验证）
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）；未提交工作树继续保留既有
        .github/workflows/quality.yml、engine_preflight.py、preflight.py、architecture*.html、
        test_app.py、test_live_engine_upgrade.py、test_project_relocation.py、任务计划文档等改动，
        以及 S1/S1.1 后端、前端、测试与文档改动，未重置、未覆盖、未提交、未发布。
  本批改动：backend/memora/application/{engine_switch.py, installations.py, engine_recovery.py}、
        backend/memora/infrastructure/runtime/environments.py、tests/{test_engine_switch.py,
        test_installations.py}、README.md、docs/decisions/0018-deployment-owned-engine-sync.md、
        docs/功能文档/architecture.md、本交接记录；未引入新升级框架，未改动 S2 契约。

本批结论
  部分完成（S1.2 范围完成，等待复审）：S0 可保留，S1/S1.1 已修复项保留；S2、R4、R5 未执行，
  Web 旧写入口（POST /api/installation/install|upgrade|cancel）保持原行为未提前退役。

实际入口
  唯一写入链保持 InstallationService.start → _run → engine_switch.execute_switch；启动进程仍经
  recover → ensure_pinned_engine → start。本批收紧的判定：
  - P1-A：switch_requires_recovery_point 先判 previous_version/指针/本地 SQLite 数据库与部署后端；
    仅 PostgreSQL 才读取 engine-provision.json，并调用 first_install_proof。证明初筛要求 journal
    非链接且 ≤4096 字节（捕获解码/JSON/字段错误）、可信 deployment.json 的 PG 平台 URL 与 journal
    target 一致、受管 shared 配置为 PostgreSQL 且数据库名 basic_memory_shared、host/port/username/
    密码与平台地址一致；随后由受信平台连接查询实际库 OID=journal oid 且 datdba=current_user，
    再由同连接参数的目标库确认无非系统关系（r/p/v/m/S/f）与非 public 用户 schema；总超时 10s、
    连接/命令超时 5s，失败/超时/换库/非空/权限不足/配置矛盾一律返回 False。启动与切换前共用同一
    判定，异步路径统一经 asyncio.to_thread，事件循环不执行同步网络 I/O；普通只读状态 GET 不触发
    网络核验；告警只记录脱敏原因。成功切换与“活动版本已等于锁定版本”的直接 bundled/受管路径清理
    残留建库日志；候选下载前失败且库仍为空可显式重试，候选接触数据库后失败因实际非空/换库或 OID
    不再匹配而失去首装资格，真实 PG 复验中旧失败任务 ID 重试得到 upgrade/recovery_point_unavailable
    且未写指针。保留恢复点保护与拒绝路径，不放宽任何验证。
  - P1-B：新增 pointer_attribution（unchanged/candidate/foreign）与 pointer_matches_candidate；
    execute_switch 异常分支与 recover 重启分支在恢复数据前先判归属：foreign 或“已标记切换但指针
    回到恢复点快照”进入 maintenance_blocked/recovery=blocked 并保留当前指针、恢复点、候选现场；
    仅 candidate 按恢复点回滚；磁盘差异检测与业务复验失败正常回滚保留；原子替换成功但
    pointer_switched 未落盘的崩溃窗口按候选归属恢复（含无恢复点的 fresh/bundled 窗口）。旧指针
    有无、managed 与 bundled、在线/重启、外来指针、落盘前中断均有正式回归，比对原始指针字节、
    未关联目录、SQLite 数据库与笔记。
  - P2-A：InstallationService.start 在服务锁内、任何新写入与同键回放之前检查 _unresolved_state
    及当前终态任务残留候选/已切换指针，以 InstallationStateInvalid（现有 409 映射）拒绝；普通进度
    写入成功不再清除未决事实；旧快照字节、_task/current、安装锁与子进程均不变；无副作用查询保留。
  - P2-B：建库日志只在需证明 PG 首装时读取；有界读取并捕获解码/JSON 异常，损坏记录按无有效证明
    处理，保留原文件与脱敏诊断，未知 PG 不被当空库；SQLite 启动不读取该日志，未吞 lifespan 任意异常。

性能
  R4、R5 未执行（本轮明确不启动）；仅 PG 首装证明新增有界数据库核验（总超时 10 秒），
  只在启动决策与切换前需要证明 PG 首装时发生，不影响普通状态查询与运行期请求。

数据与恢复
  未修改 installation.json、engine-runtime.json、恢复点元数据或数据库结构；新增判定以只读核验和
  保守阻断为主。拒绝/冲突路径保留原库、原指针、建库日志、恢复点与候选现场；成功切换后仍删除
  已核验恢复点与首次安装证明。未执行任何数据库迁移或数据修复。

验证
  环境：Windows（本机工作树），Python 3.13.12（.venv），Node v24.22.3，pnpm 12.30.1（corepack）；
    全部使用临时数据根/临时 SQLite/临时 PG 集群与合成笔记，未触碰用户真实数据。
  先复现（实现前）：
    - 外部 review_s11.py（8 项）：1 通过、5 失败、2 报错（两个指针冲突、两个未决后旧 start、
      配置偏离；两项非法 UTF-8 报错）。
    - 外部 review_s11_pg.py（真实 PG16.16）：新库被接受为首次安装，脚本退出 1，复现两次。
    - 正式定向基线随 S1.1 保持通过，未把外部脚本直接复制进仓库。
  修复后定向：
    - python -m unittest tests.test_pinned_engine tests.test_installations tests.test_engine_switch
      tests.test_engine_preflight → 总计 222，通过 216，跳过 6，失败 0，错误 0。
    - 新增正式回归覆盖：PG 证明有效首装与网络失败重试、候选下载前失败可显式重试、候选接触数据库
      后失败失去首装资格、同 OID 非空与异 OID 同名库的真实 PG opt-in 核验、shared 配置/部署地址/
      日志字段偏离与缺失证明/旧指针拒绝、同版 bundled 清理残留日志、SQLite 不读损坏日志、PG 损坏
      日志（非法 UTF-8/截断 JSON/超大/非对象）不授权、在线/重启外来指针阻断并保留现场、managed/
      bundled 指针、旧指针有无、落盘前崩溃窗口恢复、业务失败精确恢复旧指针字节与数据、未决清理
      失败/终态写入失败/残留候选阻止旧 start 与同键回放且不改快照、SQLite/PG 启动行为。
    - ruff check / ruff format --check（backend compat tests scripts）→ 通过；git diff --check → 退出码 0。
  外部复核脚本（外部目录，未拷入仓库）：
    - review_s11.py → 8 项全部通过，退出码 0。
    - review_s1_cli.py → 退出码 0（五次真实回环启动：initial failed incompatible、normal 同 A、
      retry A 创建 B failed、expired A 保持 B、预填 running ID 原 ID interrupted；PIP_NO_INDEX=1）。
    - review_s1.py → 6 通过、1 失败（预期）：唯一失败为过时的 test_wizard_shared_pg_first_install
      合成无证明成功断言，按复审要求继续拒绝。
    - review_s11_pg.py E:/memora-pg-review-yd71gize/bin → 退出码 0（PG16.16，独立回环临时集群）：
      wizard oid correct True、fresh proof True、needs backup False；模拟业务复验失败后同 OID 非空
      needs backup True；换同名新库 OID 改变、proof False、needs backup True；旧失败任务 ID 重试
      upgrade/recovery_point_unavailable 且 pointer written False；官方真实 PG 迁移约束与初始化
      失败重试测试 2 项均通过。
    - 额外以临时 PG16.16 集群运行正式 opt-in 用例
      tests.test_engine_switch.PostgresFirstInstallVerificationTests.test_real_database_binds_oid_owner_and_empty_state
      → 1 项通过（真实 OID/所有者/空库为 True；建表后 False；删库重建同名库 OID 改变后旧 OID
      为 False、新 OID 为 True）。
  完整门禁（S1.2 最终，改动后串行）：
    - .venv\Scripts\python.exe scripts\check.py → 退出码 0
      前端 lint / format:check / vitest（11 文件 80 测试）/ vite build 通过；
      ruff check / ruff format --check 通过；
      unittest discover -s tests → 总计 575，通过 542，跳过 33，失败 0，错误 0
      （跳过项为显式 opt-in PG/引擎条件项；一次较早运行出现 StreamableMCPTests.test_private_tools
      既有 httpx.ReadTimeout 稳定性波动，单独复跑及最终完整门禁均通过，未放宽超时或跳过）。

真实证据
  真实 PostgreSQL 16.16（临时回环集群、独立随机凭据、可丢弃库）：本批执行了真实 PostgreSQL 场景
  演练（外部 review_s11_pg.py）与正式 opt-in 核验用例。真实部分：PG 初始化向导 initialize/
  projects.prepare_engine 建库、shared_database 写 journal 与改名、真实 platform/engine 连接与
  OID/所有者/空库查询、真实 InstallationService 任务/指针/切换编排、真实官方 PG 迁移约束与初始化
  失败重试测试。替身边界：Basic Memory 包安装、导入探针与业务复验为替身（其中首装失败演练在真实
  引擎库中建表插入一行后抛 business_verification_failed）；未运行真实 BM 迁移、未断言数据损坏。
  离线用例全部使用临时目录/临时 SQLite、真实 BasicMemoryConfigStore 写入器与真实 journal 格式、
  合成 shared 配置；数据库核验在离线用例中以 patch _verify_first_install_database 隔离网络，真实
  核验由上述显式 opt-in 用例与外部 PG 脚本覆盖。

被阻断/未验证路径
  - 未执行真实 Basic Memory 跨版本安装与回滚、真实 Docker 构建/镜像/旧卷回退、真实浏览器、
    Linux/远端 CI；未执行 S2 前端只读化与 410 契约；未执行 R4、R5。
  - PostgreSQL 仍不支持本地可验证数据库快照：任何不能通过当前空库证明（含候选接触数据库后失败、
    旧指针/旧环境/本地数据库/旧版本提前删证、日志缺失或损坏、配置偏离、换库）的 PG 切换在需要
    恢复点时以 recovery_point_unavailable 拒绝，不做数据改动。
  - 未验证任意旧来源版本完整兼容性；仅验证当前锁定版本与有限合成源。未验证真实网络/镜像下部署
    重试人工流程（仅单测与脚本覆盖）；未验证旧版本提前删除 engine-provision.json 且未完成首装的
    PG 部署自动证明空库（按拒绝处理，需人工核对）。

回退
  可成套撤回本批改动（engine_switch.py、installations.py、engine_recovery.py、environments.py、
  tests/test_engine_switch.py、tests/test_installations.py、README.md、ADR-0018、architecture.md、
  本交接）；不涉及数据库迁移或持久文件格式变化，回退无需数据恢复；不自动提交或发布。

下一步
  S1.2 复审通过前不进入 S2。复审通过后按原计划迁移 tests/test_live_engine_upgrade.py 与
  tests/test_app.py 依赖写请求的准备流程，再将 POST /api/installation/install|upgrade|cancel 统一
  改为 410（隐藏 OpenAPI 动态路由），移除前端 Engine.vue 与写操作状态，Platform.vue 改为只读并
  更新手册/架构图/ADR-0018 状态。第一条验证命令建议：
  python -m unittest -v tests.test_pinned_engine tests.test_installations tests.test_engine_switch tests.test_engine_preflight
```

### 交接记录 · 2026-12-26 · 第三轮复审后 S1.3 补修

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S1.3 小范围补修（仅处理第三轮复审的 2 项 P1、1 项 P2、1 项 P3，保持 S1 边界）
  日期：2026-12-26（工作树验证）
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）；未提交工作树继续保留既有
        S0/S1/S1.1/S1.2 改动及用户既有 .github/workflows/quality.yml、engine_preflight.py、
        preflight.py、architecture*.html、test_app.py、test_live_engine_upgrade.py、
        test_project_relocation.py、任务计划文档等改动，未重置、未覆盖、未提交、未发布。
  本批改动：backend/memora/application/{engine_switch.py, installations.py, engine_recovery.py}、
        backend/memora/infrastructure/runtime/environments.py、tests/{test_engine_switch.py,
        test_installations.py}、README.md、docs/decisions/0018-deployment-owned-engine-sync.md、
        docs/功能文档/architecture.md、本交接记录；未引入新升级框架，未改动 S2 契约。

本批结论
  部分完成（S1.3 范围完成，等待复审）：S0/S1/S1.1/S1.2 可保留；S2、R4、R5 未执行，
  Web 旧写入口（POST /api/installation/install|upgrade|cancel）保持原行为未提前退役。

实际入口
  写入链保持 InstallationService.start → _run → engine_switch.execute_switch；启动进程仍经
  recover → ensure_pinned_engine → start。本批收紧：
  - P1-A：Installation 新增向后兼容可选字段 recovery_required、previous_pointer_present、
    publish_pointer_sha256。备份阶段持久化是否需要恢复点及恢复点记录的原指针存在性；写指针前
    持久化完整指针预期字节摘要，发布与校验共用 environments.serialize_pointer（写指针改为二进制
    精确字节，跨平台一致）。execute_switch 的 persist 现返回 _finish 的 bool 结果，发布意图
    持久化失败不继续写指针；成功/回滚/失败终态先可靠落盘再清理恢复点并释放维护，终态落盘失败
    保留维护、恢复点、指针与候选现场（或由重启按恢复点完成可核验回滚）；成功终态落盘后清理前
    中断重启仍保持新状态并清理遗留恢复点。recover 对运行中任务区分“已显式记录无需恢复点且原
    指针不存在的首装”与升级/旧版本/维护中/缺证任务：恢复点缺失或损坏时后者保留当前指针、候选、
    残留恢复点、配置和数据并进入 maintenance_blocked（recovery=blocked/failed），不退化为首装；
    历史任务缺证且存在升级迹象同样阻断；仅真实首装/新证据匹配时撤回本任务候选指针。第二次重启、
    自动同步、旧任务 ID 重试与旧 Web start() 均不能解除阻断。
  - P1-B：在线流程区分“尚未尝试发布”与“已尝试发布”；未发布时指针变化直接按冲突处理，不再因
    bundled 目标版本相同而回滚。发布前持久化完整指针摘要作为任务级证据（bundled 无唯一环境 ID
    也适用）；旧记录无摘要时仅唯一 managed 环境 ID 保留兼容归属，bundled 旧记录有歧义时阻断。
    恢复流程（execute_switch 与 recover 共用）在停进程/加载存储/验证恢复点后、第一处恢复写入前
    复核当前指针仍匹配本任务发布证据，并在 _restore_pointer 最终替换或删除指针前再次复核；冲突时
    保留尚未覆盖的指针、外部笔记、数据库、恢复点与候选并进入维护阻断（恢复状态 blocked），不
    报告已恢复。未宣称跨进程原子保证；保留真实候选已写入、写后未落盘窗口、managed/bundled 与
    业务失败精确回滚正例。
  - P2：environments 的 URL 解析边界统一捕获 sqlalchemy.exc.ArgumentError（首装证明初筛、
    deployment_uses_postgres、database_configuration_parseable），engine_recovery 的平台 URL 解析
    同步捕获。非法引擎地址不给首装资格、不探测、不输出凭据；ensure_pinned_engine 在地址无法解析
    时脱敏告警并跳过启动同步，保留配置与日志、不影响管理面启动，也不扩大 lifespan 全局异常捕获；
    直接 switch_requires_recovery_point 仍返回需要恢复点，显式切换保留 PostgreSQL 无快照拒绝。
  - P3：discard_first_install_proof 仅删除结构有效（非链接、≤4096 字节、合法 UTF-8/JSON 对象、
    name/target/oid 合法）的过期日志；损坏/超大/非法字节保留原文件并记录脱敏告警。同版引擎已激活
    的清理路径不发网络探针；合法过期日志仍清理。ADR、架构说明与 README 已同步该约定。

性能
  R4、R5 未执行。新增的摘要计算、文件结构校验与两处指针复核均为本地有界操作；不新增网络探针，
  普通只读状态查询不变。

数据与恢复
  未修改 installation.json / engine-runtime.json / 恢复点元数据 / 数据库的持久格式（Installation
  新增字段可选且有默认值）；写指针序列化改为精确 UTF-8 字节，字节内容与既有 JSON 结构兼容。
  所有拒绝/冲突路径保留原库、原指针、建库日志、恢复点、候选与外部现场；终态未可靠落盘前不删除
  恢复点、不释放维护。未执行数据库迁移或数据修复。

验证
  环境：Windows（本机工作树），Python 3.13.12（.venv），Node v24.22.3，pnpm 12.30.1（corepack）；
    全部使用临时数据根/临时 SQLite/临时 PG 集群与合成笔记，未触碰用户真实数据。
  先复现（实现前）：
    - review_s12.py（8 项）：1 通过、6 失败、1 报错；完整恢复点对照通过，缺失/损坏/成功终态写入
      失败、两个外部指针窗口、损坏日志保留失败，非法 URL 报错。
    - review_s12_pg.py（真实 PG16.16）：wizard/换所有者拒绝通过，但非法引擎 URL 使 lifespan 报
      ArgumentError 退出 1；首次运行复现成功。
  修复后定向：
    - python -m unittest tests.test_pinned_engine tests.test_installations tests.test_engine_switch
      tests.test_engine_preflight → 总计 235，通过 229，跳过 6，失败 0，错误 0。
    - 新增正式回归覆盖：完整/缺失/损坏恢复点重启对照（旧指针字节、笔记、候选、残留点、维护）、
      终态写入失败保留现场与连续失败重启恢复、发布意图写入失败不发布、成功落盘后清理前中断不回滚；
      未发布 bundled 同版外部指针、回滚停进程外部高版本指针、恢复前与最终指针前复核；旧升级缺证
      阻断、第二次重启/自动同步/旧 ID 重试/旧 start 不解除阻断；非法引擎 URL 直接判断与应用启动
      跳过且不探测；同版激活保留损坏 journal、有效 journal 清理。
    - ruff check / ruff format --check（backend compat tests scripts）→ 通过；git diff --check → 0。
  外部复核脚本（外部目录，未拷入仓库）：
    - review_s12.py → 8 项全部通过，退出码 0。
    - review_s12_pg.py E:/memora-pg-review-yd71gize/bin → 退出码 0（真实 PG16.16，独立回环临时
      集群）：wizard oid correct True、fresh proof True、needs backup False；同 OID 换所有者拒绝
      proof；lifespan ready；首装模拟业务失败后同 OID 非空 needs backup True；换同名新库 OID 改变、
      proof False、needs backup True；旧失败任务 ID 重试 upgrade/recovery_point_unavailable 且
      pointer written False；仓库 3 项 PG 测试（PostgresFirstInstallVerificationTests、迁移约束、
      初始化失败重试）均通过。
    - review_s11.py → 8 项全部通过，退出码 0。
    - review_s11_pg.py E:/memora-pg-review-yd71gize/bin → 退出码 0（2 项通过）。
    - review_s1_cli.py → 退出码 0（五次真实回环启动行为保持预期）。
    - review_s1.py → 6 通过、1 失败（预期）：唯一失败仍为已过时的无证明 PG 首装成功断言，现按
      安全契约得到 upgrade/recovery_point_unavailable。
  完整门禁（S1.3 最终，串行）：
    - .venv\Scripts\python.exe scripts\check.py → 退出码 0
      前端 lint / format:check / vitest（11 文件 80 测试）/ vite build 通过；
      ruff check / ruff format --check 通过；
      unittest discover -s tests → 总计 588，通过 555，跳过 33，失败 0，错误 0
      （跳过项为显式 opt-in PG/引擎条件项；本机 node-runtime 无 pnpm shim，使用临时 corepack
      pnpm shim 启动门禁后已删除，未修改仓库脚本；本轮完整门禁未出现 idle_timeout 报错）。

真实证据
  真实 PostgreSQL 16.16（临时回环集群、独立随机凭据、可丢弃库）：执行了真实向导建库
  initialize/projects.prepare_engine、真实 shared 配置写库日志与改名、真实 OID/所有者/空库
  核验、真实 FastAPI lifespan 启动（非法引擎 URL 场景 lifespan ready）、真实任务/指针/切换编排
  与仓库 PG 集成测试 3 项。替身边界：Basic Memory 包安装、导入探针与业务复验为替身（首装失败
  演练在真实引擎库建表插入后抛 business_verification_failed）；离线用例使用临时目录/临时 SQLite、
  真实配置写入器与真实 journal 格式，数据库核验以 patch 隔离网络。未运行真实 BM 迁移。

被阻断/未验证路径
  - 未执行真实 Basic Memory 跨版本安装与回滚、真实 Docker 构建/镜像/旧卷回退、真实浏览器、
    Linux/远端 CI；未执行 S2、R4、R5。
  - PostgreSQL 仍无本地可验证数据库快照；不能通过当前空库证明或需要恢复点的 PG 切换继续以
    recovery_point_unavailable 拒绝。恢复点缺失/损坏、外部指针冲突、恢复期间归属变化均保持
    维护阻断与现场，不自动恢复、不重放、不宣称原子跨进程保证。
  - 未验证任意旧来源版本完整兼容性；未验证真实网络/镜像下部署重试人工流程；旧版本若已提前删除
    engine-provision.json 且未完成首装的 PG 部署需人工核对。

回退
  可成套撤回本批改动（engine_switch.py、installations.py、engine_recovery.py、environments.py、
  tests/test_engine_switch.py、tests/test_installations.py、README.md、ADR-0018、architecture.md、
  本交接）；不涉及数据库迁移或持久文件格式变化，回退无需数据恢复；不自动提交或发布。

下一步
  S1.3 复审通过前不进入 S2。复审通过后按原计划迁移 tests/test_live_engine_upgrade.py 与
  tests/test_app.py 依赖写请求的准备流程，再将 POST /api/installation/install|upgrade|cancel 统一
  改为 410（隐藏 OpenAPI 动态路由），移除前端 Engine.vue 与写操作状态，Platform.vue 改为只读并
  更新手册/架构图/ADR-0018 状态。第一条验证命令建议：
  python -m unittest -v tests.test_pinned_engine tests.test_installations tests.test_engine_switch tests.test_engine_preflight
```

### S1.4 关停保护与测试隔离收尾交接（待复审冻结 S1）

```
批次        S1.4（基线：fa50fbe + 未提交工作树，含 S1.3 与 S1.4 补修）
状态        已完成实现、正式回归与定向验证；待独立复审确认后冻结 S1 进入 S2

改动摘要
  1. 正向发布与切换窗口关停保护（前轮 S1.4 已落盘，本轮保留）：
     - engine_switch.py：write_pointer 放入独立任务并在 CancelledError 下循环 shield 等待线程退出；
       业务复验与恢复复验（verify_restored_runtime）最后一次登记检查后再次校验指针归属；
       persist_terminal 落盘前补齐 finished_at，成功/回滚/失败终态落盘后的清理移入
       cleanup_after_commit，清理异常或取消不回滚已提交终态。
     - engine_recovery.py：discard_recovery_point 补 import contextlib，parent.rmdir 忽略 OSError。
     - installations.py：切换窗口内非用户取消保持 running 快照与维护状态交由重启精确归属；
       recover() 先持久化恢复终态，再清理恢复点和候选目录并释放维护；新增可选证据字段
       initial_pointer_present / initial_pointer_sha256，仅证明未进切换窗口且指针未变时按
       interrupted 处理。
  2. 终态写盘与回滚指针恢复关停保护（应用并核对 S14-reference.patch）：
     - installations.py：新增 _last_written 与 job_snapshot()；终态尚未成功替换正式文件时，
       GET 与同幂等键回放继续返回最近一次已写入状态，正常进度仍实时可见。
     - installations.py：_finish() 先拷贝快照再异步写盘，等待底层线程完成后再处理取消；
       仅进度写入在写盘空闲后重抛 CancelledError，终态写入把真实写入结果返回给 persist_terminal()。
     - installations.py：close() 在切换窗口内检测到已进入回滚（failed_stage 非空且 status==running）
       时不再取消任务，等待回滚写旧指针、复验与终态记录完成。
     - api/admin.py：GET /api/installation/job 改为返回 service.job_snapshot()。
  3. 测试隔离修复（应用并核对 S14-test-isolation.patch）：
     - tests/test_installations.py：test_terminal_persist_failure_blocks_start_without_writing
       注册 addCleanup 恢复原先进程级维护标志，并显式断言写盘失败时维护确实开启。
  4. 正式回归测试：
     - tests/test_engine_switch.py：ShutdownAndPostCommitTests 新增终态写盘成功/失败期间
       close() 等待及 job_snapshot() 不泄露未提交状态、回滚写旧指针期间 close() 等待至
       rolled_back 收尾等回归用例。

验证（Windows 本机工作树，Python 3.13.12，临时 SQLite 与合成 BM）
  - 外部复核脚本：
    - review_s14.py → 6/6 通过（退出码 0）。
    - review_s13.py → 12/12 通过（退出码 0）。
    - review_s12.py → 8/8 通过（退出码 0）。
    - review_s11.py → 8/8 通过（退出码 0）。
    - review_s1_cli.py → 5 次真实回环启动通过（退出码 0）。
  - 测试隔离复现序列（同进程 11 项）：
    - test_terminal_persist_failure_blocks_start_without_writing + EngineStartLockTests +
      UpdateServiceTests → 11/11 通过（0.589s）。
  - 联合定向测试（engine 4 组 + EngineStartLockTests + UpdateServiceTests + test_architecture）：
    - 总计 265 项，259 通过、6 跳过、0 失败、0 报错（50.290s）。
  - 代码检查：
    - ruff check / ruff format --check backend tests scripts → 通过（130 文件格式一致）。
    - git diff --check → 退出码 0（仅换行提示）。
  - 未验证 / 既有独立项：
    - 当前 shell PATH 中无 pnpm / node，未在本轮执行完整 scripts/check.py（需在含 pnpm 的
      环境从头复跑完整门禁）。
    - review_s13_bootstrap.py（向导先显示失败后立即重试 409）保持独立观察项，未改动。
    - PG 脚本 review_s12_pg.py / review_s11_pg.py 未在本轮复跑（待复审环境核验）。
    - 真实 Basic Memory 跨版本迁移与回滚、Docker、浏览器、Linux 与远端 CI 仍未验证。

回退
  可成套撤回 installations.py、engine_switch.py、engine_recovery.py、api/admin.py、
  tests/test_engine_switch.py、tests/test_installations.py 与本交接记录；不涉及数据库迁移。

  下一步
  独立复审确认 S1.4 收尾及含 pnpm 环境的完整门禁后，冻结 S1 并正式进入 S2（先迁移
  tests/test_live_engine_upgrade.py 与 tests/test_app.py，再成套退役三条旧写接口）。
```

### 交接记录 · 2026-12-30 · S2 后台只读与旧写接口退役

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S2（后台只读、旧写接口退役、测试迁移、前端只读与文档同步；按执行方案 §5）
  日期：2026-12-30（工作树验证；S1.4 已由最终复审通过并冻结，基线 fa50fbe + 全部未提交工作树）
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）；未提交工作树继续保留既有
        S0–S1.4 与用户既有改动，未重置、未覆盖、未提交、未发布。
  本批改动：
    - backend/memora/api/admin.py：三条固定旧 POST 路径 /api/installation/install、/upgrade、
      /cancel 共用拒绝处理（_retired_admin：未登录 401、普通成员 403、管理员 410，均 no-store；
      管理员 410 固定 detail「引擎随平台版本交付，请联系部署维护人员。」），不解析版本/幂等键、
      不访问任务服务、不触碰 start/cancel/锁/文件；动态 /api/installation/{action} 分发删除；
      三个旧路径 include_in_schema=False；GET /api/installation、/job、/local 保持只读与 no-store；
      /api/admin/overview 的 basic_memory 增量返回 job_id/job_status（来自 job_snapshot，只读）；
      /api/admin/engine/status 的 candidate_hint 改为「引擎版本随平台版本交付，不提供后台选版或在线切换」，
      job_id 使用一次快照。共享引擎维护、平台升级、项目同步、个人维护路由未改。
    - frontend/src/api/client.ts：移除 installationCancelUrl 与 installationSubmitUrl；保留
      installationJobUrl/CatalogUrl/LocalUrl 与 engineStatusUrl/engineCompatibilityUrl。
    - frontend/src/installation.ts：移除 submitInstall/submitSync/cancelInstallation/submitting/
      cancelling/pendingKey/newKey；保留 installation、installing、pollingError、poll、
      monitorInstallation（只读轮询、断网只重新获取状态、切换账号清空、迟到响应丢弃、页面/终态刷新）；
      终态 toast 与预期失败原因改为联系部署维护人员。
    - frontend/src/admin/Platform.vue：完全只读（删除同步/重试/取消按钮、确认框、提交态、
      canSync/syncLabel/cancelable/syncDisabled/sync/cancel 与 actionError）；展示当前/锁定版本、
      来源、存储/向量、任务 ID 与状态、只读进度与恢复提示；异常时提示保留恢复现场并联系部署维护人员；
      保留任务终态自动刷新概览与 warning 告警。
    - frontend/src/admin/Engine.vue：已无生产路由挂载（/admin/engine 仍重定向 /admin），文件删除；
      SharedMaintenance.vue 去掉 submitting 导入与禁用条件（保留 installing/运行中/维护冲突保护）；
      Settings.vue 共享设置入口、/admin/engine/settings 路由与 updates.ts/Update.vue 的同名
      submitInstall（平台自身升级）全部保留不变。
    - frontend/src/InstallProgress.vue：网络错误按钮改为「重新获取状态」（仍只 GET）；
      失败/阻断/中断/恢复提示改为联系部署维护人员，不再提示“可随时重新提交/重试”；保留进度、
      刷新恢复、超时重连与终态展示。
    - frontend/src/engineStatus.ts：失败/超时/取消等文案去掉“重新提交/重试同步/检查更新”指向。
    - backend/memora/infrastructure/runtime/environments.py：invalid_pointer warning 去掉“切换版本”
      提示，改为恢复兼容镜像或备份并联系部署维护人员；backend/memora/application/installations.py：
      中断/候选回退 guidance 去掉“请重新提交”指向，改为联系部署维护人员。
    - tests/test_app.py：删除依赖旧 POST 或旧 cancel 的 4 个用例，改为 5 组真实回归：
      (1) 三旧路径在无参数/锁定版/其他版本/错误版本/Header 与查询幂等键/重复请求下按 401/403/410
      拒绝且 no-store，断言 start/cancel 未被 await、job_snapshot、指针、候选目录、installation.json
      与安装锁均不变；(2) OpenAPI 隐藏三条旧路径与动态 /api/installation/{action}，保留只读 GET；
      (3) 服务层 start 准备任务后验证 GET /job no-store、任务 ID、progress/终态、同键回放、
      资源冲突 409、成员/未登录拒绝、idempotency 与只读查询无外网/无引擎启动副作用；
      (4) 维护窗口写写入仍 409、旧 POST 仍 410；(5) 概览返回 job_id/job_status。
    - tests/test_live_engine_upgrade.py：check_switch_drill 不再 POST 旧写接口；第一段 lifespan
      关闭自动同步，确认 synced=true、原文可读、indexed 检索命中同一条记录的 project_id +
      path=周报/本周.md + preview 标记；关闭第一段后同临时部署再次进入 lifespan 并显式
      MEMORA_AUTO_SYNC_ENGINE=1，通过生产启动决策创建单一 upgrade 任务并轮询 /api/installation/job；
      保留原笔记/附件/配置/数据库/映射/环境/维护/回滚断言，rollback 注入仍在第二段前就绪；
      _wait_search 改为解析结构化的同条命中校验（拒绝外项目命中、标记与路径分属两条、先别条后目标），
      并新增 OfflineSearchPollingTests 三条反例（离线可跑）。
    - frontend/tests/engine.test.ts / installation.test.ts / navigation.test.ts：旧 Engine.vue
      选版/提交/取消/迟到响应测试改为只读展示、旧书签重定向、平台概览无写按钮/无取消/任务 ID/
      终态自动刷新/维护阻断提示；新增只读轮询网络错误“重新获取状态”不发 POST、刷新丢弃旧终态、
      模块不导出三个写函数；平台升级 submitInstall/submitSync 同名测试未删（updates.test.ts 保持）。
    - README.md、docs/decisions/0002-installation-jobs.md、0017-pinned-engine-delivery.md、
      0018-deployment-owned-engine-sync.md（状态改已实施并补 S2）、docs/功能文档/architecture.md、
      architecture-overview.html、backend-architecture.html、frontend-architecture.html：同步只读
      后台、410 契约、旧客户端刷新/停止重试说明、共享维护/平台升级/个人同步保留，不改历史验证记录。

本批结论
  S2 实现与离线验证完成，等待独立复审；S1 冻结结论保留。R4、R5 未执行，不合并本批。
  真实浏览器验证（旧书签、刷新、断网恢复、切换账号、无安装写请求、平台升级/共享维护/个人同步）
  尚未执行，按方案在 S2 交接前由复审/真实环境完成；不得宣称已具备发版条件。

实际入口
  - 后台写入链已收口：Web 路径不再产生任务；引擎任务只由 cli.py → app.py:lifespan →
    InstallationService.recover / ensure_pinned_engine → start（含一次性 MEMORA_ENGINE_RETRY_JOB_ID）
    创建，保留 S1 恢复/未决/降级/维护阻断边界。
  - 旧写路径：POST /api/installation/{install,upgrade,cancel} → _retired_admin → 401/403/410，
    无任务服务调用；动态 /installation/{action} 已不存在（404 由 missing 路由承接）。
  - 只读入口保留：GET /api/installation、/installation/job（job_snapshot，no-store）、
    /installation/local、/api/admin/engine/status、/api/admin/overview、/api/admin/engine/compatibility；
    概览/状态只读不启动引擎、不访问外网。
  - 保留能力：POST /api/admin/update/*、/api/admin/engine/setup/*（GET/PUT 配置）、
    /api/admin/engine/vector-job、/api/admin/engine/restart、/api/workspace/projects/sync、
    /api/workspace/runtime/restart 与个人维护语义不变；前端 updates.ts submitInstall 是平台升级同名
    函数，未删除。
  - 原回归迁移去向：旧写接口 422/取消阶段 409/202 幂等测试迁到服务层 start 与生命周期回归
    （tests/test_installations.py 保留 131 项）；Web 拒绝矩阵迁到 test_app 新回归；live drill
    迁到两段 lifespan 与真实启动决策；前端旧写测试迁到只读/无写请求回归。

性能
  R4、R5 未执行。本批无新增性能路径；移除后台写轮询中的提交/取消逻辑与旧选版页，只读轮询
  请求更少（每页一次 /api/installation/job + 概览刷新）。

数据与恢复
  未修改 installation.json / engine-runtime.json / 恢复点 / 数据库 / 项目映射结构；旧写接口零副作用，
  任务、指针、候选、维护状态与未决状态保留；已存在的历史任务（含 failed/cancelled）仍可只读查询，
  受控部署重试仍只读消费已落盘终态 ID；恢复点与维护阻断逻辑未改。未执行数据库迁移或数据修复。

验证
  环境：Windows（本机工作树），Python 3.13.12（.venv），Node v24.22.3 / pnpm 12.30.1（corepack；
    本机 node-runtime 无 pnpm shim，使用 .verification/bin/pnpm.cmd 临时 shim 运行门禁后删除，未改仓库脚本）；
    数据根/数据库/候选/笔记均为临时目录与合成数据。
  定向：
    - python -m unittest tests.test_installations tests.test_engine_switch tests.test_pinned_engine
      tests.test_engine_preflight tests.test_live_engine_upgrade → 254 运行，通过 242，跳过 12，失败 0，错误 0
      （含新增 OfflineSearchPollingTests 3 项）。
    - python -m unittest tests.test_app tests.test_engine_isolation tests.test_updates → 79 运行，
      通过 78，跳过 1，失败 0，错误 0；test_app 旧写测试已迁移，无跳过新增。
    - python -m unittest tests.test_architecture → 通过。
    - 前端：pnpm run check（vue-tsc）0、lint 0、format:check 通过、vitest 11 文件 76 测试全部通过、
      vite build 成功。
    - ruff check / ruff format --check（backend compat tests scripts）→ 通过；git diff --check → 0。
  外部复核脚本（历史回归，外部目录未拷入仓库）：
    - review_s14.py 6/6、review_s13.py 12/12、review_s12.py 8/8、review_s11.py 8/8、
      review_s1_cli.py 5 次真实启动退出 0、review_s12_pg.py PG16.16 退出 0（3 项通过）、
      review_s11_pg.py PG16.16 退出 0（2 项通过）；合计拒绝项未退化。
    - review_s1.py 唯一失败仍为历史过时断言 test_wizard_shared_pg_first_install
      （期望无证明 PG 首装成功），按安全契约保持拒绝（upgrade/recovery_point_unavailable）。
  完整门禁（S2）：
    - .venv\Scripts\python.exe scripts\check.py → 退出码 0（Tee .verification/check-s2.log）
      前端 lint / format:check / vitest（11 文件 76 测试）/ vite build 通过；
      ruff check / ruff format --check 通过；
      unittest discover -s tests → 总计 602，通过 569，跳过 33，失败 0，错误 0。
      （跳过项为显式 opt-in PG/引擎/浏览器类条件项；无新增跳过，无失败/错误。）

真实证据
  本批验证为离线/合成证据：临时 SQLite、真实 FastAPI TestClient 进程内请求、真实 Pydantic 校验/
  权限依赖/HTTP 状态与缓存头、真实 OpenAPI 生成（app.openapi）、真实 OAuth/JWT 登录；
  真实 PG16.16 脚本与真实 CLI 五次启动复核通过（S1 冻结基线）；前端为 happy-dom/Vitest 挂载。
  未执行真实浏览器（旧书签、刷新、断网、换号、网络面板无安装写请求）、真实 Docker、真实 Linux/
  远端 CI、真实 BM 跨版本安装/回滚。S2 交接前按 §6.1 由真实浏览器验收补齐，Vitest 不替代浏览器。

未验证 / 风险
  - 真实浏览器交互未执行；S2 交接前需由复审/真实环境完成：登录管理员访问旧书签 /admin/engine、
    刷新、断网再恢复、切普通用户、检查网络无安装写请求、核对共享维护与平台升级页面和个人同步。
  - 真实 BM 跨版本迁移与回滚、Docker 构建与旧卷、Linux/远端 CI 仍未验证。
  - 初始化向导立即重试偶发 409 为既有独立观察项（review_s13_bootstrap.py），本批未改动初始化
    状态机；继续独立跟踪，不阻断 S2，也不得在未修复前宣称该路径无竞态。
  - 旧客户端在升级前已缓存的页面仍可能尝试旧 POST，会收到 410；需随 wheel 更新前端并停止重试，
    文档已注明；未发布前不涉及线上兼容。

回退
  本批前后端须成套回退：api/admin.py（只读 API 改动与删除的写路由）、frontend（Platform.vue、
  Installation.ts、client.ts、InstallProgress.vue、engineStatus.ts、恢复 admin/Engine.vue 与其测试）、
  tests/test_app.py、tests/test_live_engine_upgrade.py、tests/test_installations.py 对应迁移、
  README/ADR/架构文档与本交接。回退后旧写接口会重新可用（旧失败任务手动重试/取消风险回归），
  需明确告知维护者并限制该版对外使用。不涉及数据库迁移或数据恢复；未发布 S2，未自动提交。

下一步
  等待独立复审与真实浏览器验收确认 S2；通过后再评估是否按原计划进入 R4/R5（分别独立提交复审），
  并同步 S3 发布范围与 ADR 状态（不把本批离线证据当作发版验收）。
```

### 交接记录 · 2026-12-30 · S2.1 小范围补修（对应 S2-review.md）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S2.1 小范围补修（处理 S2-review.md 中的 2 项 P1 与 3 项 P2，记录 P3 决定；保持 S1 冻结边界）
  日期：2026-12-30
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）加既有未提交工作树（未提交、未推送、未执行 R4/R5）。
  本批改动：
    - frontend/src/admin/Platform.vue（P1-1、P2-1）：
      区分 running 维护窗口、maintenance_blocked/指针损坏、不可判定维护三种状态（使用 job_status 兼顾首屏任务 GET 未返回）：
      运行中仅提示等待和写入暂停；阻断时提示保留恢复现场并展示具体原因，去掉通用“按服务器备份恢复后”横幅；
      不可判定时提示只读核实。去掉 sync_required 中的 `|| !basic.version` 推断，由服务端 `sync_required` 驱动且在
      不兼容、阻断、维护待核实或切换中不再提示同步；合并重复提示为单条，区分当前可运行版本与 `pointer_version`。
    - frontend/src/InstallProgress.vue（P1-1、P2-2）：
      恢复点状态行区分「维护阻断中」「维护窗口中（写入已暂停）」「维护受限（状态待核实）」；
      无版本展示由「最新稳定版」改为「版本未记录」；只读展示层适配磁盘已有历史中断任务中的「请重新提交」文案为
      「请联系部署维护人员处理」（保留关键诊断，不批量改写历史任务文件）。
    - backend/memora/application/installations.py（P2-2）：
      切换窗口前中断的恢复指引由「未自动重试，请重新提交。」改为「未自动重试，请联系部署维护人员。」；
      保留 S1 的 recover/切换/恢复点/未决保护与内部 cancel 路径（见下 P3）。
    - frontend/src/admin/SharedMaintenance.vue（P2-3）：
      「补齐向量」「全部重建」「重启共享引擎」在 `installation.maintenance` 或 `status === 'maintenance_blocked'` 时禁用
      并显示原因说明，解除后自动恢复；未改变 `installing`/`running` 全局定义，未让普通成员轮询管理员接口。
    - frontend/src/vectorJob.ts（P2-2）：
      `runtime_missing` 提示改为「请联系部署维护人员检查或同步引擎。」；共享向量任务本身仍保留重试提示。
    - tests/test_live_engine_upgrade.py（P1-2）：
      应用 `S2-drill-reference.patch`：两段 lifespan 共用 `drill_password`；启动前确认无旧任务；
      `_wait_job` 锁定并校验任务 ID/action/target/previous_version；`switch_rollback` 记录并断言
      `injection_reached`、恢复版本与错误码。保留全部笔记、附件、配置、映射、检索及 `synced=true` 断言。
    - 正式回归测试：
      tests/test_app.py 新增 Agent 凭证访问三条退役 POST 接口返回 401 且 `no-store` 的回归；
      tests/test_installations.py 新增切换前中断恢复指引不含「请重新提交」的回归；
      frontend/tests/engine.test.ts 新增 4 组测试覆盖运行中维护窗口 vs 阻断 vs 不可判定、高版本不兼容指针、
      历史「请重新提交」适配与「版本未记录」、共享维护按钮禁用与解除恢复。

P3 决定
  - `backend/memora/application/installations.py` 中的 `cancel` 及用户取消分支仍仅由单元测试直接调用，
    无 Web 可达路径且无越权风险。按 S1 冻结边界暂予保留，作为独立 P3 后续议题跟踪，不在 S2.1 中改动 S1 核心代码。
  - `frontend/src/admin/SharedMaintenance.vue` 中共享向量任务的中断提示「已中断，请重新提交」予以保留（向量任务仍可重试）。
  - 交接记录勘误：S2 记录中曾称「中断 guidance 去掉重新提交」，实际仅修改了部分分支；已于本批 S2.1 修正并补回归。

验证
  - 复现（补修前）：
    - `review_s2_auth.py` → 退出 1（注册 200，第二次 lifespan 新密码 401 / 原密码 200）。
    - `S2_STRICT=1 review_s2.py`（shared/isolated/blocked）→ 均退出 1，复现矛盾恢复指引、高版本提示同步、
      中断提示请重新提交、维护阻断下共享维护三按钮可点。
  - 复核（补修后，使用临时目录与本机 Chrome 159）：
    - `review_s2_auth.py` → 退出 0（`Registration 434 drill_password login 555 drill_password`）。
    - `S2_STRICT=1 review_s2.py shared` → 退出 0（`当前版本 不可用` / `指针记录版本 1.2.0` / 无同步提示）。
    - `S2_STRICT=1 review_s2.py isolated` → 退出 0（单条同步提示 / 无请重新提交 / 模拟运行中维护窗口无阻断与恢复备份提示）。
    - `S2_STRICT=1 review_s2.py blocked` → 退出 0（保留恢复现场与指针冲突指引 / 无按服务器备份恢复后 / 共享维护三按钮禁用）。
  - `git diff --check` → 退出 0。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`（清除 MEMORA_/BMP_ 环境变量，scratch pnpm.cmd shim）→ 退出 0：
    - 前端 eslint（--max-warnings 0）、prettier --check、vue-tsc --noEmit、vite build 全部通过；
    - 前端 vitest：11 文件，80/80 通过；
    - ruff check / ruff format --check：通过；
    - 后端 unittest discover -s tests：604 项，571 通过，33 跳过，0 失败，0 错误（532.291s）。

未验证
  - 真实 BM 1.0.0 → 1.1.0 跨版本演练（isolated/shared 成功与回滚）本轮未重跑；S2 独立复审此前在旧版同步阶段返回 `synced=false`，
    相关诊断与真机演练仍归入 S3 未验证项跟踪（未删除 `synced` 断言）。
  - 未重跑真实 PostgreSQL、Docker、Linux、远端 CI 或联网安装/发布。

下一步
  等待 S2.1 独立复审确认；通过后按范围整理提交（注意排除无关未跟踪文档与历史改动），随后按计划推进 S3 与 R4a。
  暂不提交、不执行 R4/R5。
```

### 交接记录 · 2026-12-30 · S3 Windows 共享模式回滚 P1 修复（对应 S2.1-review.md）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S3 专项修复（S2.1 已通过独立复审；本批修复 Windows 共享模式真实 BM 回滚 P1 故障与 2 处非阻断文案）
  日期：2026-12-30
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）加本地未提交工作树（未提交、未推送、未执行 R4/R5）。

根因分析
  1. `BasicMemoryRuntime.terminate_process` 在 Windows 上直接调用 `process.terminate()`/`kill()`，仅终止
     venv/uv 启动器父 PID，未终止子进程树，导致真实 Python 子进程可能仍持有 `memory.db`、SQLite 辅助文件及
     `_rust.pyd`；同时 `stop_workspace_apis()` 使用 `gather(return_exceptions=True)` 但未记录停止异常。
  2. `engine_recovery._restore_storages` 删除 `memory.db-wal`/`-shm`/`-journal` 时直接调用一次
     `side_path.unlink()`，未对 Windows 短暂共享冲突（`WinError 32`）设置有界等待与复核。

本批改动
  - backend/memora/infrastructure/engines/basic_memory/runtime.py：
    Windows 上存在真实 `pid`（`getattr(process, "pid", None)` 兼容无 `pid` 测试替身）时，在父 PID 退出前执行
    `taskkill /PID <pid> /T /F` 清理完整进程树，并保留原有 `terminate`/`kill` 回退；
    `stop_workspace_apis()` 对 `gather` 返回的异常输出脱敏告警（仅异常类型）。
  - backend/memora/application/engine_recovery.py：
    新增仅作用于 `memory.db-wal`/`-shm`/`-journal` 的 `_unlink_sidecar(..., guard=guard)`：
    仅在 `os.name == "nt"` 且 `winerror == 32`（`ERROR_SHARING_VIOLATION`）时进行有界退避重试（上限 2s，
    运行在 `asyncio.to_thread` 中不阻塞事件循环）；`WinError 5` 等非瞬态错误、符号链接或目录替换立即失败；
    每次重试前均重跑 `_is_link` 与 `guard()` 复核指针归属，等待期间出现外来指针立即抛出 `recovery_conflict`
    并保持 `maintenance_blocked`。记录脱敏诊断（辅助文件名、winerror、尝试次数、等待毫秒数）。
  - tests/test_engine_switch.py：
    新增 `WindowsSidecarRecoveryTests`（4 项）：350ms 短暂 WAL 占用有界恢复、持续占用保持 `maintenance_blocked`
    与现场、非瞬态 `WinError 5` 仅尝试 1 次、等待期间 `guard` 检出外来指针立即以 `recovery_conflict` 中止。
  - tests/test_live_engine_upgrade.py：
    `_wait_job` 后优先断言 `injection_reached` 与期望终态，失败时输出脱敏摘要（`status`/`failed_stage`/`error`/
    `recovery_status`/`maintenance`），再核对具体数据；保留全部原有断言。
  - frontend/src/admin/SharedMaintenance.vue、frontend/src/InstallProgress.vue：
    修复 S2.1 两处非阻断文案：阻断时不再同时显示「维护期间仍可读写本地笔记」；中断指引已包含
    「联系部署维护人员」时不再重复追加末句。

验证
  - 复现（修复前）：`review_s21_wal.py` 中 350ms 短暂占用失败（仅尝试 1 次即进入 `maintenance_blocked`）。
  - 复核（修复后）：
    - `review_s21_wal.py` → ✅ 退出 0（已释放/350ms 短暂占用均 `rolled_back / restored`；持续占用 `maintenance_blocked`）。
    - `review_s21_note.py` → ✅ 退出 0（阻断时仅显示禁用与暂停写入说明；成员写笔记 409、管理员重启 409）。
  - 真实 BM 1.0.0 → 1.1.0（Windows × 临时 SQLite × 两段真实 lifespan，独立复制 venv）：
    - `shared switch_rollback`（`--diagnose`）→ ✅ 退出 0，201.9s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `shared switch_success`（`--other`）→ ✅ 退出 0，192.6s（`succeeded / completed / maintenance=False / pointer_switched=True`）
    - `isolated switch_rollback`（`--other`）→ ✅ 退出 0，199.3s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `isolated switch_success`（默认）→ ✅ 退出 0，156.9s（`succeeded / completed / maintenance=False / pointer_switched=True`）
    （四次均无 `_rust.pyd` 或 WAL 占用清理错误。）
  - `git diff --check` → ✅ 退出 0。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`（清除 `MEMORA_`/`BMP_` 环境变量，scratch `pnpm.cmd` shim）：
    - 首次运行捕获 `test_engine_contract.RuntimeStateSharingTests.test_manager_stop_workspace_apis_stops_runtime_process_table`
      （无 `pid` 测试替身）；改为 `getattr(process, "pid", None)` 后重跑通过。
    - 最终完整门禁 → ✅ 退出 0：前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（132 文件）、
      后端 unittest 608 项，575 通过，33 跳过，0 失败，0 错误（404.769s）。

未验证
  - 真实演练使用独立准备并复制的 BM venv，未验证产品联网安装路径。
  - 本轮未重跑 PostgreSQL、Docker、Linux 或远端 CI。

下一步
  等待 S3 独立复审确认；通过后按范围整理本地提交，再评估推进 R4a 性能基准。暂不提交、不执行 R4/R5。
```

### 交接记录 · 2026-12-30 · S3.1 引擎停止与回滚生命周期补修（对应 S3-review.md）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S3.1 小范围补修（处理 S3-review.md 的 2 项 P1 与 1 项 P2，及补修期间发现的 Windows taskkill 255 竞态）
  日期：2026-12-30
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）加本地未提交工作树（未提交、未推送、未执行 R4/R5）。

本批改动
  - 已应用 `S3-stop-reference.patch`：
    - backend/memora/infrastructure/engines/basic_memory/runtime.py（P1-A、P2）：
      新增 `_StopUnconfirmed`；`stop_workspace_apis()` 先对 `_api_processes` 取快照并逐项等待停止，
      仅移除已确认退出且仍是原对象的条目（保留失败或同 key 替换的新对象）；若存在停止失败或未决新对象
      则抛出 `_StopUnconfirmed`；`stop_all()` 捕获该异常以保证 lifespan 关停仍继续释放数据库等资源。
      Windows `terminate_process()` 检查 `taskkill` 退出码，在超时/异常时 `finally` 中 `kill` 并 `wait`
      辅助进程；无法确认进程树退出时即使父进程已退出也抛出 `_StopUnconfirmed`。
      另新增严格的 `_is_benign_taskkill_race(stderr_bytes)`：实测在 Windows venv 子进程场景中，
      `taskkill /T /F` 终止子进程后启动器自行退出会返回 255（约 4/10 概率），此时 `stderr` 每一条错误
      原因均为「没有此任务的实例在运行 / There is no running instance of the task」；仅在该严格条件且
      `process.wait(5)` 确认父进程退出时视为成功，其余 255 / 非零 / 拒绝访问 / 混合错误均 fail-closed。
    - backend/memora/application/engine_switch.py（P1-B）：
      无恢复点首装失败分支在撤回指针与清理候选前先执行 `await manager.stop_workspace_apis()`，
      随后在 `retract_fresh()` 中再次核对指针归属与发布摘要，冲突时进入 `conflict_blocked()`；
      停止失败则保持 `maintenance_blocked`、指针与候选现场。
  - 正式回归测试（tests/test_engine_switch.py）：
    - 按参考补丁补齐 `tests/test_engine_switch.py:458` 替身进程的 `terminate`/`wait`/`kill` 并强化退出与回收断言。
    - 新增 `StopLifecycleRegressionTests`（5 项）：发布前停止失败保留指针与追踪、恢复前停止失败不调用
      `restore_recovery_point` 且不覆盖改写标记、部分停止失败与同 key 替换、`taskkill` 非零与超时回收辅助进程、
      `_is_benign_taskkill_race` 严格解析单测（中英文竞态/空/拒绝访问/混合错误）。
    - 新增 `FreshInstallStopLifecycleTests`（3 项）：首装登记失败停止候选并清理、首装停止失败保持阻断与现场、
      首装停进程期间出现外来指针进入阻断。

验证
  - 复现（修复前）：
    - `review_s3_stop.py` → 退出 1（4/4 失败）。
    - `review_s3_process.py` → 退出 1（首装失败后真实 Python 子进程仍存活）。
    - `review_s3_taskkill.py` → 退出 1（非零与超时 2 项失败）。
  - 复核（修复后）：
    - `review_s3_stop.py` → ✅ 退出 0（4/4）。
    - `review_s3_taskkill.py` → ✅ 退出 0（3/3）。
    - `review_s3_process.py` → ✅ 连续 5 次均退出 0（实际子进程已回收且未误阻断）。
    - `review_s21_wal.py` → ✅ 退出 0（3/3）。
  - 真实 BM 1.0.0 → 1.1.0 四组组合（Windows × 临时 SQLite × 两段真实 lifespan，独立复制 venv）：
    - `shared switch_rollback`（`--diagnose`）→ ✅ 退出 0，207.7s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `shared switch_success`（`--other`）→ ✅ 退出 0，492.7s（`succeeded / completed / maintenance=False / pointer_switched=True`）
    - `isolated switch_rollback`（`--other`）→ ✅ 退出 0，141.9s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `isolated switch_success`（默认）→ ✅ 退出 0，120.5s（`succeeded / completed / maintenance=False / pointer_switched=True`）
  - `git diff --check` → ✅ 退出 0。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`（清除 `MEMORA_`/`BMP_` 环境变量，scratch `pnpm.cmd` shim）：
    → ✅ 退出 0：前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（132 文件）、
    后端 unittest 616 项，583 通过，33 跳过，0 失败，0 错误（355.587s）。

未验证
  - 真实演练使用独立准备并复制的 BM venv，未验证产品联网安装路径。
  - 本轮未重跑 PostgreSQL、Docker、Linux 或远端 CI。

下一步
  等待 S3.1 独立复审确认；通过后按范围整理本地提交，再评估推进 R4a 性能基准。暂不提交、不执行 R4/R5。
```

### 交接记录 · 2026-12-30 · S3.2 统一进程停止与未决状态收口（对应 S3.1-review.md）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S3.2 小范围补修（处理 S3.1-review.md 的 1 项 P1、1 项 P2、1 项 P3）
  日期：2026-12-30
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）加本地未提交工作树（未提交、未推送、未执行 R4/R5）。

本批改动
  - 已应用 `S31-stop-reference.patch`：
    - backend/memora/infrastructure/engines/basic_memory/runtime.py（P1、P2、P3）：
      新增 `_stop_pending: dict[Path, Process]` 与统一单实例停止入口 `_stop_api(key, process)`，
      将健康检查失败、端口握手失败、索引维护、工作区重启与 `stop_workspace_apis()` 全部收口到同一停止与注销顺序：
      确认退出且表中仍为原对象后才移除 `_api_processes`/`_ports`/`_stop_pending`；停止失败或取消时保留追踪，
      且 `running_runtime_url()` 与 `ensure_api_server()` 拒绝复用未决实例（`Engine stop unconfirmed`）；
      若此前进程树停止未确认，即使启动器父进程已退出（`returncode is not None`）仍抛出 `_StopUnconfirmed`。
      `_is_benign_taskkill_race` 拆分出 `_is_benign_taskkill_text`，改为完整原因比对（去首尾空白与句末标点），
      拒绝同一条原因中混入 `Access is denied` 等错误，并避免中文测试依赖 Windows `mbcs` 编码。
    - backend/memora/application/engine_switch.py（P2）：
      发布前 `stop_old_process` 停止失败时进入 `maintenance_blocked` 并保留维护标志、原指针与恢复点现场，
      避免后续部署重试绕过未决停止证据。`except Exception` 不捕获 `CancelledError`（`BaseException`）。
  - tests/test_installations.py：
    `_clean_env` 补充排除 `MEMORA_AUTO_SYNC_ENGINE` 与 `BMP_AUTO_SYNC_ENGINE`，避免宿主环境变量干扰默认值测试。
  - tests/test_engine_switch.py：
    按参考补丁补充 `_stop_pending` 清理并更新中文文本解析单测；新增同一条原因混合错误反例；
    新增 `HealthCheckStopLifecycleTests`（3 项）：升级健康检查失败且拒绝停止时阻断恢复并保留标记、
    索引维护与工作区重启拒绝停止时保留追踪且禁止复用、进程树停止未确认后父进程已退出仍阻断第二次停止。
    （首次全量门禁捕获 `test_app` 设置的全局 `_publisher` 干扰 `test_unhealthy_upgrade_api_stop_failure_blocks_restore`，
    补上 `patch.object(manager._runtime(), "_publisher", None)` 隔离后重跑通过。）

验证
  - 复现（补修前）：`review_s31.py`（1/6）、`review_s31_win.py`（2/3）、`review_s31_parser.py`（3/4）共 7 项失败。
  - 复核（补修后，7 个外部复核脚本全部退出 0）：
    - `review_s31.py` → ✅ 6/6
    - `review_s31_win.py` → ✅ 3/3
    - `review_s31_parser.py` → ✅ 4/4
    - `review_s3_stop.py` → ✅ 4/4
    - `review_s3_process.py` → ✅ 1/1
    - `review_s3_taskkill.py` → ✅ 3/3
    - `review_s21_wal.py` → ✅ 3/3
  - 真实 BM 1.0.0 → 1.1.0 四组组合（Windows × 临时 SQLite × 独立复制 venv）：
    - `shared switch_rollback`（`--diagnose`）→ ✅ 退出 0，191.0s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `shared switch_success`（`--other`）→ ✅ 退出 0，157.3s（`succeeded / completed / maintenance=False / pointer_switched=True`）
    - `isolated switch_rollback`（`--other`）→ ✅ 退出 0，132.1s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `isolated switch_success`（默认）→ ✅ 退出 0，742.8s（`succeeded / completed / maintenance=False / pointer_switched=True`）
  - `git diff --check` → ✅ 退出 0。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`（清除 `MEMORA_`/`BMP_` 环境变量，scratch `pnpm.cmd` shim）：
    → ✅ 退出 0：前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（132 文件）、
    后端 unittest 619 项，586 通过，33 跳过，0 失败，0 错误（378.210s）。

未验证
  - 真实演练使用独立准备并复制的 BM venv，未验证产品联网安装路径。
  - 本轮未重跑 PostgreSQL、Docker、Linux 或远端 CI。

下一步
  等待 S3.2 独立复审确认；通过后按范围整理本地提交，再评估推进 R4a 性能基准。暂不提交、不执行 R4/R5。
```

### 交接记录 · 2026-12-30 · S3.3 服务关停保护与跨平台测试修复（对应 S3.2-review.md）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：S3.3 小范围补修（处理 S3.2-review.md 的 1 项 P1 与 1 项 P2）
  日期：2026-12-30
  基线：fa50fbe（HEAD=fa50fbe80d77bfcfa198f656f58a608a30abf0e2）加本地未提交工作树（未提交、未推送、未执行 R4/R5）。

本批改动
  - 已先应用 `S32-tests-reference.patch`（复现 1/4 通过、3/4 失败），再应用 `S32-shutdown-reference.patch`：
    - backend/memora/application/installations.py（P1）：
      新增 `_close_switch_window(job)` 并在 `_run()` 切换窗口取消分支调用：
      在 `stop_old_process`/`switch`/`business_verification` 或 `pointer_switched=True` 时，先通过
      `asyncio.create_task(manager.stop_workspace_apis())` + `asyncio.shield` 循环等待确认停机
      （避免二次取消中断收尾）。确认退出后保留原有 `running` 与发布证据供下次启动按 S1 规则恢复；
      若停止失败或被取消，则落盘 `maintenance_blocked`、`maintenance=True`、`recovery.status="blocked"`
      并保留现场（对首次写盘失败重试一次），拒绝重启后自动恢复与旧 ID 重试。
      保持 `stop_all()` 的尽力清理语义以继续释放数据库等资源。
    - tests/test_engine_switch.py（P2 与正式回归）：
      `test_second_switch_is_blocked_after_unconfirmed_tree_stop` 改为在 `runtime.terminate_process` 边界模拟
      「父进程退出且抛 `_StopUnconfirmed`」，移除对 Windows `taskkill` 的隐式依赖（保留原有 Windows 专项测试）；
      新增 `ShutdownStopEvidenceTests`（3 项：拒绝停止跨两次重启与旧任务 ID、阻断快照首次写失败重试、
      确认停止保留重启恢复）及 `FreshInstallStopLifecycleTests.test_first_install_shutdown_keeps_candidate_when_stop_fails`。

验证
  - 复现（补修前）：
    - `review_s32_shutdown.py` → 2/4 通过、2/4 失败（退出 1）。
    - `review_s32_posix.py` → 0/1 通过、1/1 失败（退出 1，`AssertionError: _StopUnconfirmed not raised`）。
    - 先应用 `S32-tests-reference.patch` → 4 项新增正式回归 1/4 通过、3/4 失败。
  - 复核（补修后）：
    - 4 项新增正式回归 → ✅ 4/4 通过（1.384s）。
    - 全部 9 份外部复核脚本（29 项）→ ✅ 29/29 通过，全部退出 0：
      `review_s32_shutdown.py`（4/4）、`review_s32_posix.py`（1/1）、`review_s31.py`（6/6）、
      `review_s31_win.py`（3/3）、`review_s31_parser.py`（4/4）、`review_s3_stop.py`（4/4）、
      `review_s3_process.py`（1/1）、`review_s3_taskkill.py`（3/3）、`review_s21_wal.py`（3/3）。
    - Ruff 检查与格式（132 文件）及 `git diff --check` → ✅ 全部通过。
  - 真实 BM 1.0.0 → 1.1.0 四组组合（Windows × 临时 SQLite × 独立复制 venv）：
    - `shared switch_rollback`（`--diagnose`）→ ✅ 退出 0，163.8s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `shared switch_success`（`--other`）→ ✅ 退出 0，140.0s（`succeeded / completed / maintenance=False / pointer_switched=True`）
    - `isolated switch_rollback`（`--other`）→ ✅ 退出 0，134.0s（`rolled_back / restored / maintenance=False / pointer_switched=False`）
    - `isolated switch_success`（默认）→ ✅ 退出 0，142.5s（`succeeded / completed / maintenance=False / pointer_switched=True`）
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`（清除 `MEMORA_`/`BMP_` 环境变量，scratch `pnpm.cmd` shim）：
    → ✅ 退出 0：前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（132 文件）、
    后端 unittest 623 项，590 通过，33 跳过，0 失败，0 错误（388.516s）。

未验证
  - 真实 Linux 实机与 GitHub Actions 远端 CI 未运行（P2 使用 POSIX 生产分支替身复核）。
  - 真实演练使用独立准备并复制的 BM venv，未验证产品联网安装路径。
  - 未重跑 PostgreSQL、Docker 或浏览器。

下一步
  等待 S3.3 独立复审确认；通过后按范围整理本地提交（排除 `graph-interaction-execution-plan.md`、外部脚本、日志与临时环境），
  随后评估推进 R4a 性能基准。暂不提交、不执行 R4/R5。
```

### 交接记录 · 2026-12-30 · R4a 性能基线测量（历史探索记录，已被 R4a.1 替代）

> **勘误（2026-12-30 R4a.1 复审）**：本节数据来自初版脚本（绕过 Agent 真实调用链与锁、隐藏 worker 可继承环境变量、全局探针导致并发占比超过 100%）。**撤回本节关于“主要争用发生在文件系统，而非项目级锁”的结论**；以紧随其后的 **R4a.1 正式基线**为准。

```text
批次、日期、基线与验证 HEAD
  批次：S0–S3 已本地提交冻结（commit `8b7acb4`，45 文件，`graph-interaction-execution-plan.md` 保持未跟踪）；
        本批新增 `scripts/benchmark_project_evidence.py` 并完成 R4a 基准测量，未修改任何生产代码。
  日期：2026-12-30
  环境：Windows 10、Python 3.13.12、HEAD `8b7acb4`；每组 `(mode, size)` 使用独立子进程、临时目录与临时 SQLite，
        清除继承的 `MEMORA_`/`BMP_` 变量；合成笔记 4 KiB/篇（含中文与多层子目录），预热后 5 轮取中位数。
  引擎口径：offline（无运行引擎）+ online_idle_stub（受控空闲检查点替身，非真实 BM 进程）。

离线实测结果（中位数，ms；未受背景线程噪声干扰，单写 manifest_calls=1，2x 并发=2）
  | 规模（含目标笔记） | 冷扫描 | 热扫描 | 人类 PUT（扫描占比） | Agent 写入（扫描占比） | 同项目 2x | 跨项目 2x |
  |---|---:|---:|---:|---:|---:|---:|
  | 101 篇（0.39 MiB） | 143.31 | 137.81 | 204.18（71.8%） | 179.59（81.9%） | 278.62 | 247.50 |
  | 1,001 篇（3.91 MiB） | 1393.70 | 1361.65 | 1382.58（95.2%） | 1353.41（97.0%） | 1709.31 | 1658.80 |
  | 3,001 篇（11.73 MiB） | 3851.99 | 3763.55 | 3813.80（97.7%） | 3826.82（98.5%） | 4583.87 | 4624.81 |

在线空闲替身口径（online_idle_stub，仅作量级参考）
  - 101 篇：人类 PUT 334.86 ms（2 次扫描，82.4%），Agent 332.51 ms。
  - 1,001 篇：人类 PUT 2854.16 ms，Agent 2753.49 ms。
  - 3,001 篇：人类 PUT 8420.45 ms，Agent 8540.83 ms，同项目 2x 10700.32 ms，跨项目 2x 10963.73 ms。
  （注：在 online_idle_stub 模式下 `manifest_calls_median` 偏高于理想值 2，受 `app.py` 后台任务与
    并发计数探针叠加影响；精确单次扫描开销以上述 offline 口径为准。）

结论（回答 §7 R4a 三个问题）
  1. 耗时随什么增长：严格随项目文件数量与总字节数线性增长（O(N)）；101 → 1,001 → 3,001 篇的
     `directory_manifest` 中位数为 137.81 → 1,361.65 → 3,763.55 ms。在线空闲检查点匹配时会再次复扫，
     保存总耗时近似翻倍。
  2. 扫描占用多少请求时间：扫描是绝对主瓶颈。离线 101 篇占 71.8%–81.9%，1,001 篇占 95.2%–97.0%，
     3,001 篇占 97.7%–98.5%。
  3. 竞争写入是否受影响：明显受影响。3,001 篇离线 2x 并发总耗时由单写 ~3.82 s 升至 ~4.58–4.62 s，
     且同项目与跨项目几乎一致，说明主要争用发生在文件系统元数据与磁盘 I/O，而非项目级锁。
  - **建议进入 R4b**：在保持 `directory_manifest` 序列化字节级等价与全部安全检查的前提下，
    消除单次遍历中重复的 `stat`/`lstat`/`exists`/`is_file` 系统调用，并用本脚本同机同数据复测验证收益。

未验证
  - 未运行真实 BM 进程下的在线保存基准（仅 offline 与 online_idle_stub）。
  - 未在 Linux / macOS 文件系统上测量。
  - 本批未改生产代码，故未重跑全量 `scripts/check.py`（仅对新增脚本执行 ruff check/format）。

下一步
  确认后执行 R4b（仅限 `infrastructure/project_storage.py:directory_manifest` 及其测试，不改归属语义与持久化格式）。
```

### 交接记录 · 2026-12-30 · R4a.1 性能基线修订（对应 R4a-review.md）

```text
批次、日期、基线与范围
  批次：R4a.1 基准修订（处理 R4a-review.md 的 2 项 P1 与 1 项 P2；未修改任何生产代码，未执行 R4b/R5，未提交）
  日期：2026-12-30
  基线：HEAD `8b7acb4`（S0–S3 保持冻结）；脚本 SHA-256：`7321eb608a839b0d`
  环境：Windows 10、NTFS (Windows)、Python 3.13.12；每篇笔记严格 4,096 字节（含中文与多层目录），
        项目总篇数严格等于 100 / 1,000 / 3,000；预热 1 轮后测量 5 轮取中位数；
        引擎口径：offline 与 online_idle_stub（仅模拟在线发现/登记/独立预期状态，使用真实 `_index_checkpoint_matches`；
        未运行真实 BM 进程）。
  工作树保护：现有未跟踪目录 `users/` 保持原样，未读取正文、未删除、未暂存或提交；
              `graph-interaction-execution-plan.md` 保持未跟踪排除。

本批改动
  - scripts/benchmark_project_evidence.py：
    - P1-1 自隔离：任何入口（含隐藏 worker）均自建 `TemporaryDirectory`、独占创建 `platform.db`、
      在导入 `memora` 前清理 `MEMORA_`/`BMP_`/`BASIC_MEMORY_` 并 `chdir` 入临时根；校验 `DATA_ROOT`、
      SQLite 路径及项目目录归属与唯一性；参数校验改用显式 `_require()`（不依赖 `assert`）；失败输出脱敏。
    - P1-2 真实生产链路：经同一 ASGI 应用与真实 REST PUT（人类 `/api/workspace/projects/.../notes/...`、
      Agent `/api/agent/v1/projects/.../notes/...`），使用真实人类/Agent 凭据、`AgentMemory.update`、
      生产 `Workspace` 锁与 `Project` 锁；并发写入不同笔记/不同项目；每轮核对 HTTP 200、返回/落盘摘要、
      锁获取与释放、Agent 调用计数与 `refresh_ownership_evidence == [True]`。
    - P2 统计口径：改用 `contextvars.ContextVar` 按请求独立计数（单请求扫描占比均 <= 100%）；
      区分批次墙钟、单请求耗时、项目锁/工作区锁等待与持有时间、扫描耗时与次数、首次生成后扫描与热扫描；
      每组负载独立预热 1 轮；`online_idle_stub` 保留真实 `_index_checkpoint_matches`。
  - tests/test_benchmark_project_evidence.py（3 项轻量测试）：
    覆盖直接调用 worker 隔离、非法参数拒绝且哨兵零变更、小型 `online_idle_stub` 单请求扫描占比 `<= 100%`。

离线实测结果（中位数，ms；真实 REST 与真实锁，每轮 5 样本）
  | 规模 | 首次/热扫描 | human_solo（占比） | human_same（项目锁等） | human_sibling（锁等） | agent_solo（占比） | agent_same（WS锁等） | agent_sibling（WS锁等） |
  |---|---:|---:|---:|---:|---:|---:|---:|
  | 100 | 301.26 / 177.82 | 237.14（75.91%） | 501.73（235.67） | 371.67（0.0） | 260.03（71.47%） | 524.62（242.91） | 535.86（243.20） |
  | 1,000 | 8481.49 / 1395.24 | 1464.42（95.42%） | 2942.50（1485.45） | 1875.12（0.0） | 1464.51（94.32%） | 2921.41（1414.23） | 2943.84（1434.67） |
  | 3,000 | 22860.73 / 4159.76 | 4273.23（97.99%） | 8932.08（4317.48） | 5111.20（0.0） | 4363.51（97.71%） | 8160.21（4011.34） | 7948.76（3973.89） |

在线空闲替身实测结果（online_idle_stub，中位数，ms；单写 2 次扫描，2x 并发 4 次扫描）
  | 规模 | 首次/热扫描 | human_solo（占比） | human_same（项目锁等） | human_sibling | agent_solo（占比） | agent_same（WS锁等） | agent_sibling（WS锁等） |
  |---|---:|---:|---:|---:|---:|---:|---:|
  | 100 | 467.68 / 174.66 | 408.07（85.85%） | 809.49（395.24） | 532.39 | 425.20（82.76%） | 886.45（417.97） | 869.51（415.90） |
  | 1,000 | 4698.38 / 1319.07 | 2722.92（97.43%） | 5529.05（2766.33） | 3230（见日志） | 2714.69（96.93%） | 5366.13（2689.09） | 5384.84（2667.82） |
  | 3,000 | 15441.70 / 3931.31 | 7832.73（98.82%） | 15674.37（7834.98） | 9397.54 | 7945.26（98.66%） | 15957.10（7936.62） | 16369.58（8143.74） |

更正后的结论
  - 单写耗时由 `directory_manifest` 全量扫描主导（离线 100/1,000/3,000 篇分别占 71%–76%、94%–95%、97.7%–98.0%；
    在线空闲替身下因复扫近似翻倍，占比达 82.8%–98.8%）。
  - **并发争用确受锁串行化直接放大**：人类同项目写入在项目锁处串行等待（3,000 篇等待 ~4.32 s / 在线替身 ~7.83 s），
    跨项目写入无项目锁等待（0.0 ms）；Agent 写入还受 Workspace 锁约束，同项目与跨项目均发生 Workspace 锁排队
    （3,000 篇等待 ~3.97–4.01 s / 在线替身 ~7.94–8.14 s）。优化 `directory_manifest` 可同时缩短单写耗时与持锁等待。

验证
  - 复现（修订前）：`review_r4a_isolation.py` 退出 1（直接 worker 修改模拟部署并写入 12 篇）；
    `review_r4a_probe.py` 证实 `real_AgentMemory_update=0`、`project_lock_seen_during_do_write=0`、`do_write_evidence_False=3`。
  - 复核（修订后）：
    - `review_r4a_isolation.py`：直接调用 worker 返回 1 且未触碰模拟部署（`changed supplied scratch deployment False notes 0`），
      父入口退出 0、`cwd_users False`（仅因字段按要求重命名为 `first_scan_after_seed_ms` 而在旧脚本读取键名 `cold_manifest_ms` 处报 `KeyError`）。
    - `tests.test_benchmark_project_evidence`：✅ 3/3 通过（26.244s）。
    - `git diff --check`：✅ 退出 0。
    - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`：✅ 退出 0：
      前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（134 文件）、
      后端 unittest 626 项，593 通过，33 跳过，0 失败，0 错误（395.499s）。

未验证
  - 未运行真实 BM 进程在线保存性能；未在 Linux/macOS 文件系统测量。

下一步
  等待 R4a.1 独立复审确认；通过后按 §7 R4b 仅优化 `directory_manifest` 冗余元数据调用，用本脚本同机同数据复测验证收益。
```

### 交接记录 · 2026-12-31 · R4b `directory_manifest` 冗余遍历优化

```text
批次、日期、基线与范围
  批次：R4a.1 已单独本地提交冻结（commit `6a4fe54`，3 文件，排除 `users/` 与 `graph-interaction-execution-plan.md`）；
        本批完成 R4b，仅优化 `backend/memora/infrastructure/project_storage.py:directory_manifest` 及相应测试；
        未修改归属复核时机、锁语义、完整内容哈希、目录身份校验或持久化格式；暂未提交、未进入 R5。
  日期：2026-12-31
  基线：HEAD `6a4fe54`
  原始 JSON 证据（仓库外临时目录，仅记录文件名与 SHA-256 前 16 位）：
    - `r4b-before.json`（`e27a68b6959cfb9f`）
    - `r4b-after.json`
    - `r4b-after-3000.json`

本批改动
  - backend/memora/infrastructure/project_storage.py：
    将 `directory_manifest` 由 `os.walk` + 多次重复 `_is_link`/`exists`/`is_dir`/`is_file`/`stat` 改为
    单次 `os.scandir` 递归遍历：
    - 每条目仅调用一次 `entry.stat(follow_symlinks=False)`；
    - 新增 `_stat_is_link` 校验 `stat.S_ISLNK` 与 Windows `FILE_ATTRIBUTE_REPARSE_POINT`（拒绝符号链接与联接点）；
    - 打开文件后通过 `os.fstat(handle.fileno())` 确认普通文件且读取字节数与 `st_size` 一致，保留完整 SHA-256；
    - 保留起止两次根身份 `os.stat(root, follow_symlinks=False)` + `samestat` 校验，以及完全一致的遍历与序列化顺序。
  - scripts/benchmark_project_evidence.py：
    按 R4a.1 非阻断建议修正 `engine_adapter` 反映实际 `--modes`，`filesystem` 明确标注未探测文件系统类型。
  - tests/test_directory_manifest_r4b.py（5 项）：
    覆盖 Unicode/空目录/空文件/大附件逐字节等价于冻结参考实现、同大小同 mtime 改内容检测、
    扫描期间替换根目录拒绝、`os.scandir` 读失败抛出 `StorageConflict`、Windows 联接点拒绝。

同机同脚本离线对照（中位数，ms；`offline` 模式，每组 5 样本，4,096 B/篇）
  | 规模 | 热扫描 | `human_solo` | `human_same`（项目锁等） | `human_sibling` | `agent_solo` | `agent_same`（WS锁等） | `agent_sibling`（WS锁等） |
  |---|---:|---:|---:|---:|---:|---:|---:|
  | 100 | 215.57 → 136.87（-36.5%） | 327.02 → 165.49（-49.4%） | 527.71 → 376.04（-28.7%，259→179） | 479.86 → 356.62（-25.7%） | 502.09 → 171.95（-65.8%） | 725.88 → 401.11（-44.7%，265→165） | 624.12 → 431.33（-30.9%，285→175） |
  | 1,000 | 1406.85 → 773.05（-45.1%） | 1453.23 → 780.72（-46.3%） | 3051.99 → 1912.43（-37.3%，1491→844） | 2144.26 → 1251.21（-41.6%） | 1623.70 → 1942.54*（+19.6%） | 3504.50 → 2357.22（-32.7%，1682→1073） | 5543.85 → 2191.92（-60.5%，1638→1031） |
  | 3,000（复测） | 4050.78 → 2592.21（-36.0%） | 4162.38 → 2842.34（-31.7%） | 8438.39 → 5195.69（-38.4%，4335→2552） | 5125.01 → 3205.79（-37.4%） | 4211.32 → 2666.07（-36.7%） | 8727.83 → 5002.86（-42.7%，4348→2318） | 9412.35 → 5155.40（-45.2%，4270→2393） |
  （注：R4b 首轮 1,000 篇 `agent_solo` 中位数上升 19.6%、范围 `1,431.24–4,314.39 ms`，原因未确认；
    首轮 3,000 篇 `warm_scan` 为 `20,268.24 ms`、`human_solo` 为 `6,424.67 ms`，复测 `r4b-after-3000.json`
    分别降至 `2,592.21 ms` 与 `2,842.34 ms`，两轮结果均保留。）

验证
  - `tests.test_directory_manifest_r4b`：优化前 5/5 通过（0.233s），优化后 5/5 通过（0.127s）。
  - `git diff --check`：✅ 退出 0。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`：✅ 退出 0：
    前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（135 文件）、
    后端 unittest 631 项，598 通过，33 跳过，0 失败，0 错误（814.453s）。

未验证
  - 本轮对照仅覆盖 `offline` 模式与 Windows 环境，未重跑 `online_idle_stub` 复测、真实 BM 或 Linux/macOS。

下一步
  等待 R4b 独立复审确认；通过后单独提交 R4b，再按 §8 执行 R5（`ProjectService` 职责拆分）。暂不提交、不进入 R5。
```

### 交接记录 · 2026-12-31 · R4b.1 安全复核恢复与显式栈补修（对应 R4b-review.md）

```text
批次、日期、基线与范围
  批次：R4b.1 小范围补修（处理 R4b-review.md 的 2 项 P1 与 1 项 P2；未提交、未进入 R5）
  日期：2026-12-31
  基线：HEAD `6a4fe54`；当前 `project_storage.py` SHA-256 前 16 位：`4811be25f4c80adf`
  原始 JSON 证据（仓库外临时目录，仅记录文件名与 SHA-256 前 16 位）：
    - `r4b-before.json`（`e27a68b6959cfb9f`，优化前 `offline`）
    - `r4b1-after-offline.json`（`69f964498c92566e`，R4b.1 `offline`）
    - `r4b1-after-stub.json`（`1b06ace56469939e`，R4b.1 `online_idle_stub`）

本批改动
  - backend/memora/infrastructure/project_storage.py：
    - P1-1（文件读取后改名/替换防护）：打开前以 `os.stat(file_path, follow_symlinks=False)` 校验普通文件，
      读取并关闭后再次独立 `os.stat(file_path, follow_symlinks=False)`，核对非链接/联接点、普通文件、
      `after_info.st_size == size` 及 `_same_file_identity(opened_info, after_info)`（`st_ino` 非零且 `samestat` 相等）；
      任一不符或缺失立即抛出 `StorageConflict` / `StoragePathViolation`，不返回部分清单。
    - P1-2（延迟进入子目录前复核）：每次从栈弹出待遍历目录时，先独立执行 `os.stat(directory_path, follow_symlinks=False)`
      校验非符号链接/联接点且为普通目录，再调用 `os.scandir`。
    - P2（深层目录栈溢出）：将递归 `walk` 改为显式栈（逆序压入升序排序的 `subdirs`），
      保持深度优先前序与逐字节一致的序列化输出，不再受 Python 调用栈深度限制。
  - tests/test_directory_manifest_r4b.py（增至 9 项）：
    新增文件关闭后改名拒绝、同路径等长替换拒绝、父目录列举后子目录改为 Windows 联接点拒绝、
    `sys.setrecursionlimit(64)` 下 72 层目录与冻结参考逐字节一致。

同机同脚本 R4b.1 离线对照（`r4b-before.json` → `r4b1-after-offline.json`，中位数 ms，5 样本）
  | 规模 | 热扫描 | `human_solo` | `human_same`（项目锁等） | `human_sibling` | `agent_solo` | `agent_same`（WS锁等） | `agent_sibling`（WS锁等） |
  |---|---:|---:|---:|---:|---:|---:|---:|
  | 100 | 215.57 → 133.86（-37.9%） | 327.02 → 186.24（-43.0%） | 527.71 → 332.47（-37.0%，259→154） | 479.86 → 253.38（-47.2%） | 502.09 → 172.38（-65.7%） | 725.88 → 383.43（-47.2%，265→159） | 624.12 → 374.87（-39.9%，285→167） |
  | 1,000 | 1406.85 → 842.15（-40.1%） | 1453.23 → 891.67（-38.6%） | 3051.99 → 1808.45（-40.7%，1491→891） | 2144.26 → 1117.12（-47.9%） | 1623.70 → 978.24（-39.8%） | 3504.50 → 1900.85（-45.8%，1682→923） | 5543.85 → 1869.68（-66.3%，1638→889） |
  | 3,000 | 4050.78 → 2785.74（-31.2%） | 4162.38 → 3082.76（-25.9%） | 8438.39 → 6312.57（-25.2%，4335→3061） | 5125.01 → 3861.96（-24.6%） | 4211.32 → 2789.11（-33.8%） | 8727.83 → 6838.96（-21.6%，4348→3406） | 9412.35 → 7695.38（-18.2%，4270→3444） |

R4b.1 `online_idle_stub` 实测（`r4b1-after-stub.json`，中位数 ms，5 样本）
  | 规模 | 热扫描 | `human_solo`（占比） | `human_same`（项目锁等） | `human_sibling` | `agent_solo`（占比） | `agent_same`（WS锁等） | `agent_sibling`（WS锁等） |
  |---|---:|---:|---:|---:|---:|---:|---:|
  | 100 | 115.21 | 280.33（75.3%） | 585.16（269.14） | 430.07 | 305.98（74.1%） | 697.10（314.40） | 588.16（283.91） |
  | 1,000 | 1016.03 | 3122.19（95.7%） | 3479.59（1714.95） | 2288.61 | 1834.58（95.3%） | 3772.54（1901.99） | 3688.83（1803.41） |
  | 3,000 | 2521.78 | 7057.11（98.4%） | 13145.38（6645.75） | 7570.95 | 5847.98（97.8%） | 10296.44（5157.46） | 10590.80（5249.59） |

验证
  - 复现（补修前）：`review_r4b.py` 4 通过 / 2 失败 / 1 报错；`review_r4b_evidence.py` 旧版通过、新版失败（将改名后的 `a.md` 写入 DB）。
  - 复核（补修后）：
    - `review_r4b.py --reference`：✅ 7/7 通过（exit 0）。
    - `review_r4b.py`：✅ 7/7 通过（exit 0）。
    - `review_r4b_evidence.py`：✅ 2/2 通过（exit 0，`approved=False`、`changed=False`、`recorded=[]`）。
    - `tests.test_directory_manifest_r4b`：✅ 9/9 通过（0.248s）。
    - Ruff 检查与格式（135 文件）及 `git diff --check`：✅ 全部通过。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py`：✅ 退出 0：
    前端 lint/格式/构建、Vitest 11 文件 80/80、Ruff 检查与格式（135 文件）、
    后端 unittest 635 项，602 通过，33 跳过，0 失败，0 错误（473.542s）。

未验证
  - 未运行真实 BM 进程在线保存性能；未在 Linux/macOS 文件系统测量。

下一步
  等待 R4b.1 独立复审确认；通过后单独提交 R4b/R4b.1，再按 §8 进入 R5a。暂不提交、不进入 R5。
```

### 交接记录 · 2026-12-31 · R5a `ProjectService` 引擎类型与依赖收紧（含测试契约补修）

```text
批次、日期、基线与范围
  批次：R5a（收紧 `ProjectService` 的 `engine` 类型与依赖注解，并补齐测试替身 `KnowledgeEngine` 契约适配；
        未拆分业务逻辑，未进入 R5c/R5d）
  日期：2026-12-31
  基线：HEAD `0f82919`（R4b/R4b.1 已本地提交，排除 `users/` 与 `graph-interaction-execution-plan.md`，未推送）
  本批提交范围（4 文件）：
    - backend/memora/application/projects.py
    - tests/test_engine_contract.py
    - tests/legacy_engine.py
    - docs/任务计划/architecture-remediation-plan.md（本交接记录）

本批结论
  完成：生产代码通过独立复审并应用 `R5a-test-contract.patch` 补齐测试替身契约，`review_r5a.py` 5/5 通过，
  定向测试与完整质量门禁通过，满足单独提交 R5a 并进入 R5c 的条件。

实际入口与盘点
  - 全仓 30 处 `ProjectService(...)` 直接构造盘点（`backend/`、`tests/`、`scripts/`、`compat/`）：
    - 生产默认装配（1 处）：`backend/memora/api/dependencies.py:31` 传入 `default_engine(DATA_ROOT)`；
    - 省略 `engine` 参数（2 处）：`tests/test_config_publication.py:357`、`tests/test_engine_contract.py` 装配测试（走 `None` → `default_engine(data_root)`）；
    - 显式注入已适配引擎（1 处）：`tests/test_engine_contract.py` 装配测试 `FakeEngine().as_knowledge_engine()`；
    - `FakeProjectServiceIntegrationTests` 集成夹具（1 处）：`tests/test_engine_contract.py:1259` 改为通过 `FakeEngine().as_knowledge_engine()` 注入；
    - `CompatEngine` 测试替身（25 处：`tests/test_concurrency.py` 7 处、`tests/test_project_relocation.py` 18 处）：
      `tests/legacy_engine.py:444` 改为继承 `KnowledgeEngine` 并通过 `super().__init__(...)` 装配原有测试端口，保留既有作用域实现与测试 patch 点。
  - `backend/memora/application/projects.py` 改动：
    - 引入 `KnowledgeEngine`（来自 `memora.application.ports.engine`）；
    - `ProjectService.__init__(..., engine: KnowledgeEngine | None = None)` 保留 `None` 默认装配语义；
    - `self._engine: KnowledgeEngine = engine`；
    - `@property def engine(self) -> KnowledgeEngine`；
    - `_scope(...) -> EngineScope` 与 `_scope_for_storage(...) -> EngineScope`。
  - `tests/test_engine_contract.py` 新增/更新 `ProjectServiceEngineContractTests`（2 项）：
    - `test_engine_type_hints_are_tightened_to_knowledge_engine`：使用 `inspect.getattr_static` 读取 `property.fget` 并校验 `__init__`、`engine`、`_scope`、`_scope_for_storage` 的类型注解；
    - `test_default_engine_assembly_and_explicit_injection`：使用未绑定数据库的 `async_sessionmaker()`（移除局部类型忽略），校验默认装配、显式注入及 `_instance`、`_locks`、`_project_locks` 实例隔离。

性能
  本批仅调整类型注解与测试替身继承装配，不涉及运行时路径变化，未重跑基准。

数据与恢复
  未修改存储结构、锁顺序、事务边界、恢复流程或持久化格式。

验证
  环境：Windows（本机工作树），Python 3.13.12（`.venv`），Node.js v24.24.0，pnpm 11.25.0；运行前清理 `MEMORA_*`、`BMP_*`、`BASIC_MEMORY_*` 环境变量。
  - 独立复核脚本 `review_r5a.py`：补丁前 2 通过 / 3 失败（exit 1）→ 补丁后 ✅ 5/5 通过（0.872s，exit 0）。
  - 五组定向测试：`tests.test_engine_contract`、`tests.test_architecture`、`tests.test_project_relocation`、
    `tests.test_concurrency`、`tests.test_config_publication`
    → ✅ 总计 152 项，151 通过，1 跳过（`test_engine_start_safe_rejects_symlinked_registered_path`，Windows 创建符号链接权限限制），0 失败，0 错误（171.652s，exit 0）。
  - 代码检查：`ruff check backend compat tests scripts`、`ruff format --check backend compat tests scripts`
    （135 文件一致）、`git diff --check` → ✅ 全部通过。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py` → ✅ 退出码 0：
    前端 lint / format:check / build 通过，Vitest 11 文件 80/80；
    后端 unittest 总计 637 项，604 通过，33 跳过，0 失败，0 错误（454.699s）。
    33 项跳过按实际原因分类：22 项显式 opt-in 真实 Basic Memory 运行时测试、3 项显式 opt-in PostgreSQL 测试、8 项 Windows 符号链接创建权限限制。

未验证
  - 本轮未重跑真实 BM、PostgreSQL、Docker、Linux/macOS 或远端 CI。
  - 独立复审已用外部 mypy 2.5.0 对照验证本轮生产代码减少 48 条诊断且补丁后本轮新增诊断为 0；仓库历史静态类型问题不在本轮范围。

回退
  可成套撤回 R5a 单独提交（4 文件）；不涉及数据恢复。

下一步
  单独本地提交 R5a 四个文件（不推送，排除 `users/` 与 `graph-interaction-execution-plan.md`），随后按 §8 进入 R5c（在 `application/project_services/ownership.py` 先分离归属证据纯逻辑，再分离证据刷新、检查点确认、待验复核与根身份核验）。
```

### 交接记录 · 2026-12-31 · R5c 项目归属证据纯逻辑与服务职责分离

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：R5c（分两步完成：先将 `_manifest_files`、`_index_checkpoint_matches` 纯逻辑拆入
        `application/project_services/ownership.py` 并验证等价，再分离归属证据刷新、检查点确认、
        离线待验复核与根身份核验；未搬迁登记、同步或启动发布逻辑，未进入 R5d）
  日期：2026-12-31
  基线：HEAD `38789f7`（R5a 四个文件已单独本地提交，未推送）
  本批改动（工作树未提交）：
    - backend/memora/application/project_services/__init__.py（新增）
    - backend/memora/application/project_services/ownership.py（新增）
    - backend/memora/application/projects.py（原公开/内部入口委托 `ownership.py`）
    - scripts/benchmark_project_evidence.py（迁移 `directory_manifest` 探针 patch 到 `ownership` 调用点）
    - tests/test_architecture.py（新增 `project_services` 禁止反向导入 `application.projects` 的 AST 守卫及反例）
    - tests/test_project_relocation.py（迁移两处 `directory_root_identity` patch 到 `ownership` 并断言 `call_count >= 1`）
    - `tests/test_project_ownership_r5c.py`（新增 7 项纯逻辑、扫描次数、离线待验保护、双窗口修订号漂移中止、共享锁获取顺序（含进入 `project_gate` 前校验 `workspace_lock` 已持有及反向锁顺序检出）与取消释放、异常身份与目录缺失不重建测试）
    - docs/任务计划/architecture-remediation-plan.md（本交接记录）
  排除项：现有未跟踪目录 `users/` 与 `docs/任务计划/graph-interaction-execution-plan.md` 保持原样未触碰、未暂存。

本批结论
  完成：生产拆分通过独立复审，应用 `R5c-lock-order.patch` 后 `review_r5c_lock.py` 正常顺序通过且故意反转锁顺序正确失败（exit 0）；
  保留唯一 `ProjectService` 与同一套 `session_factory`、引擎、实例锁、工作区锁、项目门及异常类身份；无双向导入、无新增静态类型诊断，满足单独提交 R5c 并进入 R5d 的条件。

实际入口
  - 纯函数层（`memora.application.project_services.ownership`）：
    - `manifest_files(manifest)`、`index_checkpoint_matches(status, manifest)`；
    - `ProjectService._manifest_files` 与 `ProjectService._index_checkpoint_matches` 保留原签名并直接委托上述实现。
  - 证据与根身份服务（`ProjectOwnershipService`）：
    - 在 `ProjectService.__init__` 中装配单个 `self._ownership`，通过窄回调共享同一 `session_factory`、
      `workspace_lock`（`self._locks`）、`project_gate`（`self._project_locks`）、`project_root`、
      `_running_url`、`_registry_rows`、`_index_status`、`_index_checkpoint_matches` 及原异常类型
      （`ProjectStorageMissing`、`ProjectPathViolation`、`ProjectQuarantined`）；
    - `ProjectService` 公开与内部入口 `refresh_ownership_evidence`、`finalize_ownership_checkpoint`、
      `finalize_pending_checkpoints`、`reconcile_ownership_evidence`、`_defer_first_index_checkpoint`、
      `_bound_memory_id`、`_verify_root_identity` 全部保留原签名与异常身份，委托 `self._ownership` 执行。
  - 迁移的测试/基准 patch 调用点：
    - `tests/test_project_relocation.py` 第 2592、2651 行：`memora.application.projects.directory_root_identity`
      迁至 `memora.application.project_services.ownership.directory_root_identity`，并新增 `call_count >= 1` 断言确认命中；
    - `scripts/benchmark_project_evidence.py` 第 137、289、336 行：`directory_manifest` 探针迁至 `ownership` 模块（脚本 SHA-256 前 16 位：`a9597367d004d315`）。

性能
  同机串行运行 `scripts/benchmark_project_evidence.py`（5 样本取中位数，4,096 B/篇；原始 JSON 保存在仓库外，SHA-256 前 16 位：
  `r5c-after-offline.json` `6209e7bdc40cae7c`、`r5c-after-stub.json` `2cc0662c8feff193`）：
  - 扫描次数严格保持不变：`offline` 单写 `scans=1`、2x 并发 `scans=2`；`online_idle_stub` 单写 `scans=2`、2x 并发 `scans=4`。
  - `offline` 中位数（ms，括号对比 R4b.1 `r4b1-after-offline.json`）：
    - 100 篇：热扫描 `101.12`（R4b.1 `133.86`），`human_solo` `164.64`（`186.24`），`human_same` `347.42` / 项目锁等 `157.96`（`332.47` / `154`），`agent_solo` `182.52`（`172.38`），`agent_same` `390.13` / WS锁等 `171.95`（`383.43` / `159`）；
    - 1,000 篇：热扫描 `891.96`（`842.15`），`human_solo` `967.77`（`891.67`），`human_same` `2490.50` / 项目锁等 `1270.12`（`1808.45` / `891`），`agent_solo` `1037.71`（`978.24`），`agent_same` `2014.77` / WS锁等 `999.40`（`1900.85` / `923`）；
    - 3,000 篇：热扫描 `3466.74`（`2785.74`），`human_solo` `3135.06`（`3082.76`），`human_same` `5924.59` / 项目锁等 `2885.72`（`6312.57` / `3061`），`agent_solo` `3352.62`（`2789.11`），`agent_same` `5780.13` / WS锁等 `2942.86`（`6838.96` / `3406`），`agent_sibling` `6105.96` / WS锁等 `2870.43`（`7695.38` / `3444`）。
  - `online_idle_stub` 中位数（ms，括号对比 R4b.1 `r4b1-after-stub.json`）：
    - 100 篇：热扫描 `99.04`（`115.21`），`human_solo` `270.07`（`280.33`），`agent_solo` `286.39`（`305.98`）；
    - 1,000 篇：热扫描 `996.91`（`1016.03`），`human_solo` `1822.91`（`3122.19`），`agent_solo` `1950.05`（`1834.58`）；
    - 3,000 篇：热扫描 `2614.10`（`2521.78`），`human_solo` `5961.28`（`7057.11`），`human_same` `11350.21` / 项目锁等 `5605.06`（`13145.38` / `6645.75`），`agent_solo` `6126.54`（`5847.98`），`agent_same` `11134.51` / WS锁等 `5553.95`（`10296.44` / `5157.46`）。
  - 结论：所测负载扫描次数不增加。千篇离线人类同项目双写首轮耗时上升，独立对照复测未复现同等幅度的差异（R5a `1,795.26 ms` → R5c `1,813.06 ms`，+1.0%；项目锁等待 `894.60 ms` → `886.82 ms`，-0.9%）。未观察到稳定的锁等待退化。

数据与恢复
  未修改数据库 schema、事务边界、锁获取顺序（`workspace_lock` → `project_gate`）、离线待验保护、目录替换隔离或持久化清单格式；外部缺失目录绝不被自动重建。

验证
  环境：Windows 10，Python 3.13.12（`.venv`），Node.js v24.24.0，pnpm 11.25.0；运行前清理 `MEMORA_*`、`BMP_*`、`BASIC_MEMORY_*` 环境变量。
  - 锁顺序复核脚本 `review_r5c_lock.py`：补丁前未检出反向锁顺序（exit 1）→ 应用 `R5c-lock-order.patch` 后 ✅ 正常顺序 7/7 通过且反向锁顺序被正确检出（exit 0）。
  - 第一小步纯函数等价验证：`tests.test_architecture`、`tests.test_project_ownership_r5c`、`tests.test_project_relocation.IndexCheckpointTests` → ✅ 16/16 通过（17.523s，exit 0）。
  - 外部静态类型核查（`uvx mypy==2.5.0 --follow-imports=silent --explicit-package-bases`）：
    - 新增模块 `ownership.py`、`__init__.py` 与 `tests/test_project_ownership_r5c.py`：✅ 0 诊断（`Success: no issues found in 3 source files`）；
    - 后端全量（99 个源文件）：`161` 条诊断（与 R5a 基线 `161` 完全一致，其中 `projects.py` 仍为 `16` 条，本轮新增诊断 `0`）。
  - 定向测试组一：`tests.test_project_relocation`、`tests.test_external_project_changes`、`tests.test_concurrency`、`tests.test_config_publication`、`tests.test_directory_manifest_r4b`、`tests.test_project_ownership_r5c`
    → ✅ 总计 126 项，124 通过，2 跳过（1 项 Windows 符号链接权限限制、1 项 opt-in 真实 BM），0 失败，0 错误（197.365s，exit 0）。
  - 定向测试组二：`tests.test_architecture`、`tests.test_engine_contract`、`tests.test_engine_isolation`、`tests.test_scoped_search`、`tests.test_app`、`tests.test_shared_engine`、`tests.test_index_jobs`
    → ✅ 总计 109 项，107 通过，2 跳过（2 项 opt-in 真实 BM），0 失败，0 错误（107.861s，exit 0）。
  - 基准自检测试：`tests.test_benchmark_project_evidence` → ✅ 3/3 通过。
  - 完整质量门禁 `.venv\Scripts\python.exe scripts/check.py` → ✅ 退出码 0：
    前端 lint / format:check / build 通过，Vitest 11 文件 80/80；
    Ruff check & format:check（138 文件一致）；
    后端 unittest 总计 645 项，612 通过，33 跳过（22 项 opt-in 真实 BM、3 项 opt-in PostgreSQL、8 项 Windows 符号链接权限限制），0 失败，0 错误（589.665s）。
  - `git diff --check` → ✅ 退出码 0。

真实证据
  本批在临时数据目录与临时 SQLite 下完成全部离线/受控替身验证及性能复测；未启用真实 Basic Memory 子进程。

未验证
  - 未重跑真实 BM 在线进程（如 `tests.test_relocation_live`、`tests.test_live_runtime`）、PostgreSQL、Docker、Linux/macOS 或远端 CI。

回退
  可成套撤回工作树中上述 8 个 R5c 新增/修改文件回到 `38789f7`；不涉及数据库迁移或数据恢复。

下一步
  单独本地提交 R5c 八个文件（不推送，排除 `users/` 与 `graph-interaction-execution-plan.md`），随后按 §8 进入最后一批 R5d（先用行为测试固定 `publish_before_start` 的 `shared`/`isolated` 两条路径，再分离 `publication.py`，最后分离 `synchronization.py`，替换启动钩子对私有 `_publish_all` 的调用并补充架构守卫，完成后等待独立复审不自动提交）。
```

### 交接记录 · 2026-12-31 · R5d 登记发布、同步重试拆分与启动钩子公开化（架构整改结项待审）

```text
批次、日期、基线与验证 HEAD、未提交差异范围
  批次：R5d（分三步顺序完成：① 先在未改动基线上固定 `api/dependencies.py:publish_before_start` 的 `shared` / `isolated`
        两条启动路径行为测试；② 分离 `application/project_services/publication.py`、统一无状态 `registry_key`、
        新增启动公开发布入口并替换 `api/dependencies.py` 两处私有 `_publish_all` 调用、补 AST 架构守卫并独立验证；
        ③ 分离 `application/project_services/synchronization.py` 并完成真实 BM 1.1.0 双模式集成验收与完整门禁）
  日期：2026-12-31
  基线：HEAD `5354f79`（R5c 八个文件已单独本地提交，未推送）
  本批改动（工作树未提交，共 10 个相关文件）：
    - backend/memora/application/project_services/__init__.py（统一无状态 `registry_key`、`UNRESOLVED_RENAME_STAGES`、`RECOVERABLE_RENAME_STAGES`）
    - backend/memora/application/project_services/ownership.py（复用统一的 `registry_key` 与 `UNRESOLVED_RENAME_STAGES`，消除重复定义）
    - backend/memora/application/project_services/publication.py（新增：`PreservedProjectEntry` 与 `ProjectPublicationService`）
    - backend/memora/application/project_services/synchronization.py（新增：`ProjectSynchronizationService`）
    - backend/memora/application/projects.py（新增公开启动发布方法 `publish_shared_for_startup`、`publish_workspace_for_startup`；原发布与同步入口委托子模块，统一重导出 `registry_key`）
    - backend/memora/api/dependencies.py（`publish_before_start` 在 `shared` 与 `isolated` 分支分别调用 `publish_shared_for_startup` 与 `publish_workspace_for_startup`，不再访问任何私有 `_publish*` 方法）
    - tests/test_architecture.py（新增 `test_startup_hooks_and_api_do_not_call_private_project_publication` AST 守卫及属性/反射 `getattr` 违规反例）
    - tests/test_project_relocation.py（将 `EngineStartGateTests` 中针对 `publish_before_start` 的 3 处 `_publish_all` mock 迁移至新公开入口 `publish_workspace_for_startup` / `publish_shared_for_startup` 并确认命中）
    - tests/test_project_publication_sync_r5d.py（新增 6 项契约测试：独立/共享启动发布范围与空 `main` 放行、未决已绑定迁移拒启/`publication_scope` 协调放行/发布失败拒启/`engine_start_safe` 复验拒启、`registry_key` 跨模块单一函数身份、`synchronize` 的 `coordinate → workspace_lock → project_gate` 入门锁顺序校验与取消释放、缺失目录 vs 替换隔离异常类型保留与 `sync_pending` 标记）
    - docs/任务计划/architecture-remediation-plan.md（本交接记录）
  （注：共 10 个工作树改动/新增路径，均属 R5d；现有未跟踪目录 `users/` 与 `docs/任务计划/graph-interaction-execution-plan.md` 保持原样未触碰、未暂存。）

本批结论
  完成（待独立复审，未自动提交）：满足 R5d 及 §8 全部完成标准。API 层与启动钩子不再访问私有发布方法；
  `ProjectService` 保持唯一公开门面，与 `ownership.py`、`publication.py`、`synchronization.py` 共享同一套
  `session_factory`、引擎、实例锁（`_instance`/`_owner`）、工作区锁（`_locks`）、项目门（`_project_locks`）与 `publication_scope`。

实际入口
  - 启动前发布链路（`api/dependencies.py:publish_scope_before_start` → `publish_before_start`）：
    - `SharedEngineStorage`：校验 `publication_include()` 与 `projects.has_pending_relocation_bindings(storage)` →
      调用公开方法 `projects.publish_shared_for_startup(include_project_ids=include)` →
      复验 `projects.engine_start_safe(storage, shared=True)`；
    - `UserStorage`：匹配所属 `Workspace` → 校验 `publication_include()` 与 `has_pending_relocation_bindings(storage)` →
      调用公开方法 `projects.publish_workspace_for_startup(workspace, include_project_ids=include)`（签名仅接收单个 `Workspace`，从类型层面杜绝跨工作区混发）→
      复验 `projects.engine_start_safe(storage, workspace)`。
  - `ProjectPublicationService`（`publication.py`）：
    - 统一沿用 `"memora.application.projects"` 日志通道，保持既有脱敏诊断与日志监听兼容；
    - 收口 `prepare_engine`、`has_pending_relocation_bindings`、`engine_start_safe`、`project_id_for_registered_key`、
      `preserved_entry`、`preserved_path_safe`、`publish_shared_for_startup`、`publish_workspace_for_startup`、
      `publish`、`publish_all`、`mark_pending` 及未决任务集合查询。
  - `ProjectSynchronizationService`（`synchronization.py`）：
    - 收口 `require_usable`、`verify_registry`、`pending_bindings`、`synchronize`、`synchronize_locked`、`sync_active`；
    - 严格保持 `coordinate() → workspace_lock → project_gate` 锁顺序，以及 `ProjectQuarantined` 优先于基类 `ProjectStorageMissing` 的异常区分。

性能
  本批未修改 `directory_manifest` 或笔记保存证据刷新路径（`ownership.py` 仅将内部 `_registry_key` 替换为包级同一 `registry_key` 函数引用），R4b.1 / R5c 保存链路扫描次数与性能特征不变。

数据与恢复
  未修改数据库 schema、已发布迁移、配置文件格式、指针格式、事务提交边界或未决迁移恢复状态机；缺失目录绝不自动重建，阻塞任务继续隔离且不阻断其他健康工作区启动与同步。

验证
  环境：Windows 10，Python 3.13.12（`.venv`），Node.js v24.24.0，pnpm 11.25.0；离线门禁运行前清理 `MEMORA_*`、`BMP_*`、`BASIC_MEMORY_*` 环境变量。
  - R5d-0 基线行为固定（未改代码前）：`tests.test_project_publication_sync_r5d` → ✅ 3/3 通过（5.589s）。
  - R5d-1 `publication.py` 独立验证：
    - `mypy 2.5.0`（`__init__.py`、`ownership.py`、`publication.py`、`api/dependencies.py`、`test_project_publication_sync_r5d.py`）→ ✅ 0 诊断（5 文件）；
    - 定向测试（`test_architecture`、`test_project_publication_sync_r5d`、`test_config_publication`、`test_concurrency`、`test_project_relocation.EngineStartGateTests`）→ ✅ 41 项，40 通过，1 跳过（Windows 符号链接权限），0 失败（18.143s）。
  - R5d-2 `synchronization.py` 独立验证与全后端静态检查：
    - `uvx mypy==2.5.0 --follow-imports=silent --explicit-package-bases` 单独检查 6 个相关模块与测试（含 `synchronization.py`）→ ✅ 0 诊断（`Success: no issues found in 6 source files`）；
    - 后端全量（101 个源文件）：总诊断数由 R5a/R5c 的 `161` 条进一步降至 **`151` 条**（`application/projects.py` 由 `16` 条降至 `6` 条，`project_services/*` 全部 `0` 条，**本轮新增诊断 `0` 条**）；
    - `tests.test_project_publication_sync_r5d` + `tests.test_architecture` → ✅ 15/15 通过（8.614s）。
  - 完整离线质量门禁 `.venv\Scripts\python.exe scripts/check.py` → ✅ 退出码 0：
    前端 lint / format:check / build 通过，Vitest 11 文件 80/80；
    Ruff check & format:check（141 文件一致）；
    后端 unittest 总计 **652 项，619 通过，33 跳过，0 失败，0 错误**（438.426s；33 项跳过仍为 22 项 opt-in 真实 BM、3 项 opt-in PostgreSQL、8 项 Windows 符号链接创建权限限制）。
  - `git diff --check` → ✅ 退出码 0。

真实证据（Windows 10 × 一次性临时目录真实 Basic Memory `1.1.0` venv × 临时 SQLite × `isolated` & `shared` 双模式）
  在仓库外 `%TEMP%` 独立创建一次性 BM `1.1.0` 虚拟环境（测试结束后立即销毁，未触碰任何用户数据）：
  - `tests.test_live_runtime` → ✅ 2/2 通过（43.959s）：真实 BM 子进程启动、OpenAPI 响应与双项目同名笔记映射隔离。
  - `tests.test_external_project_changes` → ✅ 4/4 通过（97.122s，含 `test_live_restart` 的 `isolated` 与 `shared` 双模式）：跨真实进程重启、缺失目录启动保护、原笔记读取与图谱、外部改名重新关联及关联后 `POST /api/workspace/projects/sync` 同步。
  - `tests.test_shared_engine.SharedEngineTests.test_live_shared_search` + `tests.test_app.PrivateAgentTests.test_live_indexed_search` → ✅ 2/2 通过（153.008s）：真实 BM `1.1.0` 下共享模式多项目授权索引检索与私有 Agent 索引检索。
  - `tests.test_relocation_live`（6 个双模式在线移动与双项目重新关联场景）：
    - 首次整套运行（339.661s）：`test_isolated_online_move`、`test_shared_online_move`、`test_shared_dual_reassociation`、`test_shared_dual_reassociation_background_first`、`test_shared_blocked_project_does_not_block_others` 5 项通过；首项冷启动 `test_isolated_dual_reassociation` 在 45s `wait_evidence` 窗口命中 §6.1 既有观测项 `ownership evidence did not settle`（未放宽测试超时）；
    - 随后在全新一次性 BM `1.1.0` 环境单独复核 `test_isolated_dual_reassociation`（未改测试或生产超时）→ ✅ 1/1 通过（114.089s），6 个真实在线迁移/重新关联场景全部验证通过。

未验证与结项残余发布限制（按 §6、§8、§9 汇总）
  - 本轮整改三大目标（`S0–S3` 引擎随平台交付与后台只读、`R4a/R4b` 笔记保存清单遍历优化、`R5a/R5c/R5d` `ProjectService` 类型收紧与归属/发布/同步职责分离）在 Windows × SQLite × 离线全量门禁及真实 BM `1.0.0 → 1.1.0` / `1.1.0` 双模式集成范围内均已完成验证。
  - 残余未验证项与发布声明限制：
    1. 真实 Linux / macOS 实机、真实 Docker 镜像构建与容器卷切换、远端 GitHub Actions 双平台 CI（`quality-gate` / `quality-gate-windows`）尚未在当前本地未推送提交上运行；
    2. PostgreSQL 可丢弃集群的迁移、首次建库及无本地快照跨版切换拒绝尚未在本轮实机重跑；
    3. 产品外网 PyPI 联网安装路径（演练与集成均使用独立临时预装 venv）、真实浏览器手工回归、共享向量模型在线重建以及 §6.1 原 R3 遗留的 `test_relocation_live` 冷启动首次索引证据收敛耗时采样仍按原未结范围保留。

回退
  可成套撤回当前工作树 10 个 R5d 新增/修改文件回到 R5c 基线 `5354f79`；不涉及数据库迁移或持久数据恢复。

下一步
  等待 R5d 独立复审确认；复审通过后单独本地提交 R5d（排除 `users/` 与 `graph-interaction-execution-plan.md`），即可正式结束本轮架构整改并恢复产品功能开发。
```

### 交接记录 · 2026-12-31 · R5d.1 登记读取失败与启动目录复验补修（对应 R5d-review.md）

```text
批次与性质
  R5d.1 为 R5d 结构拆分之后的小范围可靠性补修，不扩大整改范围、不改动数据库 schema、
  不调整锁归属或公开入口。R5d 结构拆分保留，R5c 提交 5354f79 保留。
  本轮仅参考并落地独立复审提供的参考补丁，同时收窄共享模式发布失败的待同步写入范围，
  并补齐正式回归测试；未暂存、未提交、未推送。

问题与修复
  P1-A 读取原登记失败仍继续发布：
    - registry_client.registered_entries_by_path_key / registered_path_keys 将配置读取失败、
      结构损坏和非法登记条目转换为 EngineUnavailableError；projects._registered_entries 不再吞掉异常。
    - publication.publish_all 未捕获读取异常就终止发布，绝不调用 publish_projects、不改配置字节、
      绑定或未决任务；共享模式仅把涉及协调发布或未决迁移的工作区标记 sync_pending，避免无关工作区反复重试。
    - 正常可读时仍保留缺失原路径的旧登记，绝不新建原目录；恢复读取后可继续离线恢复与重试。
  P1-B 发布后配置丢失/损坏/读取失败仍放行启动：
    - publication.engine_start_safe 将登记读回失败归为 False，并保留受控 main、独立模式占位目录
      及显式空集合的正向语义。
    - synchronization.verify_registry 将登记读回异常转换为 ProjectRegistryUnavailable，
      synchronize_locked 保持待同步且不启动运行时，禁止把未核验映射写回业务表。
  P2 普通文件被判定为可启动目录：
    - publication._startup_directory_issue 区分 symlink/junction、missing 与 not_directory；
      engine_start_safe 只接受真实目录，并与允许暂时缺失旧路径的 preserved_path_safe 分离。

改动清单（工作树，共 11 个相关路径；与 R5d 的 10 个路径相比新增 registry_client.py）
  - backend/memora/infrastructure/engines/basic_memory/registry_client.py（新增：读取失败与非法登记显式报 EngineUnavailableError）
  - backend/memora/application/projects.py（移除 _registered_entries 的异常吞没）
  - backend/memora/application/project_services/publication.py（启动读回失败拒启、目录类型校验、收窄共享待同步写入范围）
  - backend/memora/application/project_services/synchronization.py（verify_registry 读回异常转换）
  - tests/test_project_publication_sync_r5d.py（补齐双模式 8 组启动分支矩阵、发布前读取失败零发布/配置字节与绑定任务不变/恢复重试、
    同步拒启零运行时调用与 sync_pending、verify_registry 异常身份、适配器错误与合法空集合对照、目录类型判定）
  - docs/任务计划/architecture-remediation-plan.md（第 1593 行计数 9→10 与本 R5d.1 交接记录）
  其余 R5d 路径保持不变；`users/` 与 `docs/任务计划/graph-interaction-execution-plan.md` 仍为无关未跟踪项。

验证
  - 独立复审外部复现脚本 review_r5d_start.py：16/16 通过（补修前 6 通过、10 失败，两种模式一致）。
  - 正式回归 tests.test_project_publication_sync_r5d：14 项全通过（含双模式 8 组矩阵与 blocked 读取失败/恢复重试）。
  - 定向集合（发布同步、项目迁移、配置发布、迁移、并发、引擎契约、架构）：172 项，170 通过、2 跳过、0 失败。
  - Ruff check 与 format --check：137 文件通过；git diff --check 与 git diff --cached --check 均退出码 0。
  - mypy 2.5.0：所选 8 个文件新增诊断 0 条；后端全量 101 文件 151 条，与 R5d 基线一致。
  - 完整离线质量门禁 scripts/check.py（退出码 0）：前端 lint / format:check / Vitest 80/80 / build 通过；
    后端 unittest 660 项，627 通过、33 跳过、0 失败、0 错误。
  - 真实 Basic Memory 1.1.0（%TEMP% 一次性 venv 与临时 SQLite，结束后销毁）：
    - tests.test_live_runtime：2/2 通过；
    - tests.test_external_project_changes.ExternalProjectTests.test_live_restart：isolated/shared 双模式通过
      （真实启动、同步、原笔记检索与图谱、外部改名重新关联）；
    - tests.test_relocation_live 在线移动/阻塞隔离 3/3 通过；
    - tests.test_relocation_live 双项目重新关联 3 项在 45s 证据等待窗口报
      "ownership evidence did not settle"；补修前 R5d 临时副本仅复核过其中 1 项且同样失败，
      不能据此排除此前所有场景的回归。独立复审进一步定位到 isolated 引擎启动阶段异常、
      shared 两组嵌入索引 pending 1 与模型缓存存在未完成文件，详见 R5d.2 记录。

未验证与残余限制
  - 沿用 R5d 交接所列未验证范围：Linux/macOS 与 Docker、PostgreSQL、远端 CI、真实浏览器手工回归；
    §6.1 双项目重新关联冷启动证据收敛耗时仍按原观测项保留。
  - 参考补丁不提供跨进程原子保证，也不证明不同目录具有相同身份；P2 只校验启动时路径类型。

下一步
  交回独立复审；三项登记可靠性问题关闭且证据、提交清单核对后，方可考虑提交并结束本轮架构整改。
```

### 交接记录 · 2026-12-31 · R5d.2 收尾补修与本地提交准备（对应 R5d.1-review.md）

```text
批次与性质
  R5d.2 针对 R5d.1 独立复审新发现的两个 P2 做小范围收尾，保留 R5d 结构拆分、
  R5d.1 登记可靠性修复与 R5c 提交 5354f79；不扩大架构整改范围，不暂存、不提交、不推送。

问题与修复
  P2 共享模式首次读取登记失败遗漏受影响工作区：
    - publication.publish_all 将 registered_keys 与 raw_entries 两次登记读取整体移到
      pending_tasks 与协调发布归属工作区计算之后，异常分支收到完整 affected 集合。
    - 共享模式仍只标记涉及未决迁移或协调发布的工作区，不恢复为全部工作区待同步；
      两次读取失败均零发布、配置字节与上游绑定及未决任务不变。
  P2 registered_path_keys 忽略非法路径条目：
    - registry_client.registered_path_keys 对 _entry_path 返回 None 或归一化失败
      统一抛 EngineUnavailableError，与 registered_entries_by_path_key 语义一致，
      错误消息不包含路径文本；显式空集合、首次无项目映射与合法旧条目语义不变。

改动清单（R5d.1 11 个相关路径内增量修改 3 个文件）
  - backend/memora/application/project_services/publication.py（先计算 affected 再读登记）
  - backend/memora/infrastructure/engines/basic_memory/registry_client.py（非法条目严格拒绝）
  - tests/test_project_publication_sync_r5d.py（新增 blocked_keys_error 双模式测试、
    固定两边初值后仅标记受影响工作区并核验绑定与任务不变、非法路径两方法均拒绝）

验证
  - 新增独立复核脚本 review_r5d1.py：6/6 通过（补修前 3 通过、3 失败）。
  - 上一轮外部脚本 review_r5d_start.py：16/16 通过。
  - 正式回归 tests.test_project_publication_sync_r5d：15 项全通过（新增 1 项）。
  - Ruff check 与 format --check：backend/compat/tests/scripts 共 141 文件通过；
    git diff --check 与 git diff --cached --check 退出码 0。
  - mypy 2.5.0：改动 3 文件沿用 registry_client 既有 4 条诊断，无新增诊断。
  - 完整质量门禁：前端 lint / format:check / Vitest 80/80 / build 通过；
    后端 unittest 全量 661 项，628 通过、33 跳过、0 失败、0 错误。
    因单次命令 600 秒上限，按 35 个模块分 3 组（354/152/155 项）执行同一套断言。

未验证与残余限制
  - 真实 BM 1.1.0 双项目重新关联 3 项仍未结项：isolated 出现引擎启动阶段异常；
    shared 两组在两个检索成功后仍停在 embeddings pending 1、模型缓存含未完成下载文件。
    归属证据检查在索引未完成时拒绝确认，符合既有保护设计；未放宽超时或弱化校验。
    后续在同一机器与版本下做新缓存与完整模型缓存对照，并分别跑补修前/后三个场景。
  - 真实 BM 单项目重新关联、在线移动、阻塞隔离与 tests.test_live_runtime 已通过，
    不作为双项目场景通过的依据。
  - Linux/macOS 与 Docker、PostgreSQL、真实浏览器、远端 CI 沿用既有未复核范围。

下一步
  两个 P2 关闭后，将 11 个相关工作树路径作为独立本地提交（排除 users/ 与
  docs/任务计划/graph-interaction-execution-plan.md），暂不推送；
  真实 BM 双项目重新关联作为独立集成问题跟踪，冻结架构调整并恢复产品功能开发。
```
