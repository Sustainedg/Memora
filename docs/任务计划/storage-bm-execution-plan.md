# Memora 知识库全新重建与 Basic Memory 升级兼容执行方案

**基于仓库 1c6c5d8 · A0–A5、B1/B2、C1/C2 已实施并提交；文末含逐批次交接记录，部分环境组合与最终复审待补验**

用户要在 NAS 上只配置一次 `users/<用户UUID>/project/` 同步。用户打开目录可按名称识别知识库，切换默认、重启、换容器和升级引擎都应保留该路径。下文 BM 指 Basic Memory。所有新命令、字段、接口和界面均为待实现项。本次只修改方案，实施阶段仅用隔离环境演练。

**本次重建范围**　现有部署没有需要保留的数据。按全新安装处理，使用空数据根、空平台库和全新 BM 库，从首次初始化开始。无需搬运或导入任何旧账号、项目、配置、历史或索引。不开发旧目录读取分支、目录转换工具、迁移向导或一键清空按钮。保留已有数据库建表机制及其历史测试。B 批处理未来的改名，C 批保护重建后新增的有效数据。

**重建只做一次。** 全新安装会产生新的用户 UUID 和项目 ID，需重新创建管理员、用户、Agent 与凭证，重新配置引擎和 NAS 同步路径。此后重启、重建容器及 BM 升级必须复用同一持久卷和数据库，不得重新初始化。

## 1. 执行方式

把下列内容连同本文交给执行模型。

> 在当前仓库实施本文。先读 AGENTS.md、docs/功能文档/coding-standards.md、docs/功能文档/architecture.md 及本文引用的决策，执行 git status --short，记录 HEAD。逐项核实调用链，保留无关改动。按 A0 至 C2 顺序做，每次只处理一个编号，先补失败测试再实现，每步验证后再向下。上下文不足时输出第 10 节交接记录，下轮从首个未通过项继续。只用新建临时目录、临时数据库、隔离引擎和合成笔记。不要扫描 NAS、读取真实部署配置或密钥、清空正式环境、发布或推送。不要删测试、关规则、改 BM 源码或改已发布迁移。发现上游行为与方案冲突时，用真实版本复现，报告受影响的版本和证据。未验证项不能标通过。不得根据本文虚构已存在的命令或 API。

| 交付批次 | 包含步骤 | 可交付成果 | 禁止混做 |
| --- | --- | --- | --- |
| A 全新重建 | A0–A5 | 空库初始化、新目录创建、重启持久化、目录展示和同步验收 | 不升级 BM，不切引擎模式 |
| B 项目维护 | B1–B2 | 项目显示名修改、可选目录改名、外部改名后重新关联 | 不扫描后自动认领目录 |
| C 引擎升级 | C1–C2 | 候选环境预检、受控切换、恢复、兼容状态展示 | 不重置工作区，不同时换模型或换数据库 |

A 批先在固定版本完成真实验收。A 批本身不提供跨版本承诺。每批独立评审、测试和回退。项目级改名对同步任务的影响在 B 批单独处理。可在临时环境连续开发三批，无须等待正式部署。

### 1.1 已核对的仓库入口

以下路径相对 `backend/memora/`，以执行时源码为准。

| 入口 | 现状与易错点 |
| --- | --- |
| `application/provisioning.py:create_workspace` | 新用户也创建 `Personal`，独立模式登记名 `main`，路径 `notes`。旧库见 `migrations/versions/0003_projects.py` |
| `application/projects.py`、`infrastructure/project_storage.py` | 新项目用 `projects/<项目UUID>`。创建、根路径校验、归档恢复、配置发布和引擎同步必须一起查。归档状态为 `deleted`，保留文件 |
| `application/initialization.py`、`application/projects.py:prepare_engine` | 首次向导固定 shared。共享引擎有自己的空 `main`，切换模式时会重新登记。普通注册与首个管理员都需覆盖 |
| `infrastructure/config.py`、`infrastructure/runtime/layout.py`、`manager.py` | 目前假定 `home/config`，还设置 `BASIC_MEMORY_HOME=home/notes`。不可全局替换 notes、projects 或 config |
| `api/notes.py`、`application/agent_memory.py`、`application/search.py` | 三处拼 `history/<项目ID>`。同时核查历史版本读取、附件、导出、搜索预览和图谱 |
| `infrastructure/notes/views.py`、`application/indexing.py`、`infrastructure/index_jobs.py` | 直接读 SQLite 路径、项目映射和向量统计，任务快照在 home。检查带缺省 `notes` 的旧入口和 `workspace.py` 兼容导出 |
| `infrastructure/runtime/registry.py`、`worker.py`、`runtime_server.py` | 依赖 BM 登记接口、CLI 和包接口。不能仅测子进程启动 |
| `application/installations.py`、`infrastructure/runtime/packages.py` | 原环境 pip 升级后校验已安装版本。尚无跨版本业务验收与自动回滚。平台自身升级是另一条链路 |

读 [ADR-0001](../decisions/0001-project-authorization-boundary.md)、[0003](../decisions/0003-agent-private-projects.md)、[0004](../decisions/0004-shared-projects.md)、[0005](../decisions/0005-agent-search.md) 核对身份与搜索，读 [0002](../decisions/0002-installation-jobs.md)、[0007](../decisions/0007-vector-lifecycle.md)、[0008](../decisions/0008-shared-engine.md)、[0009](../decisions/0009-first-run.md)、[0010](../decisions/0010-maintenance.md)、[0011](../decisions/0011-platform-self-upgrade.md)、[0012](../decisions/0012-memora-rename.md) 核对安装、引擎、初始化和版本切换。

## 2. 目标目录与不变量

`D` 是服务进程看到的 MEMORA_DATA_DIR。用户根目录 `H = D/users/<User.id>`，不使用 Workspace.id、邮箱或客户端路径。NAS 宿主机路径与容器路径可能不同。首次建成后固定卷挂载和新生成的用户 UUID。

```text
D/
├── users/<User.id>/
│   ├── config/
│   │   ├── basic-memory/             独立模式的 BM 配置与本地库，保留回切所需资料
│   │   │   ├── config.json
│   │   │   └── memory.db             仅默认 SQLite 场景
│   │   └── memora/
│   │       ├── history/<Project.id>/
│   │       ├── logs/
│   │       └── runtime/
│   └── project/                      同步软件只选此目录，或其中一个子目录
│       ├── 个人知识库/
│       ├── Python学习/
│       ├── 家庭生活/
│       └── Agent · 编程助手/
└── shared-engine/                    保持部署级位置，用户同步范围外
    ├── config/
    └── notes/                        共享 main 的独立空目录
```

- 每个直接子目录只绑定一个平台项目。BM 逐个登记子目录，严禁把 H、project、config 或多个项目的公共父目录登记为业务项目。笔记内部相对路径、Markdown、附件、隐藏文件及空目录原样保留。不创建目录别名或符号链接。
- 新用户首个项目显示名和文件夹均为「个人知识库」。初始项目和当前默认项目可能不同，切默认只改默认标记及相应配置，不搬文件。
- 独立模式首个项目的 `memory_project_name` 为 `main`，其余使用 `p_<完整平台UUID>`。共享模式每个业务项目统一用 `p_<完整平台UUID>`，共享 `main` 不绑定真实用户。shared 不合并个人密钥、配置或数据库。PostgreSQL 使用新建的空平台库及按模式分配的独立引擎库。
- 平台 Project.id、Workspace、Agent 绑定、授权、撤销状态、request_id、默认状态均保持。BM 的内部数字 ID 和 external_id 可能变化，需重新核对。显式 ID 查不到、已归档或无权均终止，不回落默认。只有原有允许省略 ID 的人类接口可以使用默认。
- 归档沿用现状，保留目录和名称占用，不重新授权。**归档文件、Agent 私有项目和共享项目都可能随整个 project 同步。** 平台撤权无法追回已同步副本。界面和运维说明提示只同步到可信设备，需要筛选时按子目录同步。同步不替代备份。
- 用户根只建 config 和 project。遇到不属于本次初始化的内容不得自动清空或接管。正常重启不得生成用户级 notes、projects、日志或任务快照。BM 自身的临时文件行为按真实版本检查。

## 3. A 批第一部分 · 路径与创建

### A0 固定基线，补回归夹具

1. 记录平台版本、提交、操作系统、Python、Node、pnpm、合成部署模式和 BM 版本。查阅 `docs/功能文档/vector-index.md`，先在独立虚拟环境执行第 9 节基线。记录既有失败，不把未启用的真实测试算通过。
2. 在 `tests/` 从空临时目录和空库建立夹具。两用户各有初始项目、自建同名项目、相同相对路径 `日记/今天.md`，正文带不同随机标记。另建同工作区双 Agent、显式共享授权、已撤权项目、已归档项目、历史版本、中文附件及空目录。先切换默认到自建项目。让测试能在重启后复用同一个临时根。
3. 记录文件清单与内容摘要、项目 ID、授权关系、BM 映射和各读写结果。特意构造跨用户 ID、坏路径、缺失目录和运行时离线。为全新初始化、启动重试和持久化添加失败测试。
4. 新增 ADR，编号取执行时下一个空号，写清全新安装范围、目录、模式、归档与升级边界。此时只标目标。不要修改既有迁移文件或把设计写成已通过。

### A1 元数据与唯一路径解析

1. 在 `infrastructure/db/models.py` 与新 Alembic 修订中为 Project 增加 `directory_name`、`directory_key`，对 `(workspace_id, directory_key)` 加唯一约束，保留原有名称、根路径、外键及默认唯一索引。新建项目必须同时写入两个非空字段。既有历史库测试可保留两列同为空的历史记录，运行时拒绝缺失目录字段的项目，不为其创建目录或推算旧位置。不要增加工作区布局版本、双写或历史数据回填。
2. 空库沿用现有版本化建表链路，勿重写已发布修订，勿在请求或常规启动中隐式改表。以已验证 H、固定 project、独立保存的目录名推导绝对路径，核对 `root_path` 和目录键。任一项不符即失败。用户业务路径只允许 `H/project/<合法单段目录名>`，绝不回落到 `H/notes` 或 `H/projects/<UUID>`。
3. 在 `domain/projects.py` 放纯名称规则，文件系统操作集中到 `infrastructure/project_storage.py`。由服务端验证 owner_id 对应 H，逐级拒绝软链接、junction、越界、相对穿越和项目根互换，包含 users、H 和 project 本身。先检查原路径组件再解析，写入前重验，避免检查后替换。创建必须排他，不接管已有空目录。已登记目录缺失时报告异常，不自动补空库。
4. 新增明确的工作区和引擎路径对象，显式区分用户目录与部署级共享引擎目录，提供项目根、配置目录、数据库位置、历史、日志、快照和引擎启动目录。shared 使用独立路径对象。为分散拼接路径增加自动检查及正反例，历史建表修订和引擎专用空目录限定豁免范围。

**名称规则**　沿用原显示名规则及长度上限，先检查原输入中的控制字符和非法分隔符，再做 Unicode NFC 与约定的空白规范化。拒绝空值、点段、绝对路径、末尾点或空格、Windows 设备名及其带扩展名形式、跨平台非法字符。目录键按 NFC 加 casefold 后再次 NFC，独立校验字节数、完整路径长度和数据库列容量。检查实际文件系统已有项和归档占用。Agent 先验证原始名称，再由服务端加固定 `Agent · ` 前缀，检查最终长度，不能把完整前缀交给现有普通名称正则。禁止静默截断、拼 UUID、覆盖或自动合并。

**验收**　空库建表后，目录键唯一约束生效。篡改 root_path 指向同用户另一个项目也拒绝。覆盖中文、大小写、组合字符、保留名、前缀、碰撞、并发、软链接和缺失目录。拒绝授权的请求不得访问存储或 BM。

### A2 打通所有创建、读写和引擎路径

1. 先接入读取，再开放创建。按 1.1 表逐项改调用方，同时查 `api/settings.py`、`api/admin.py`、`api/workspace.py`、`application/embedding.py`、`manager.py`、`worker.py`。明确区分个人项目根和 shared 引擎目录。对真实业务调用显式传入已授权项目根，禁止隐式落到 notes。嵌套日志、快照父目录在写入前校验并创建，维持原权限、原子写和脱敏行为。
2. 统一首个管理员、普通注册、个人项目、共享项目及 Agent 私有项目创建。按现有顺序获取协调锁和工作区锁，先处理 request_id 重试，再校验冲突、排他建目录、同事务持久化项目及关联对象和 sync_pending。数据库结果不明时先回查，仅清理本次创建且已确认回滚的空目录。崩溃遗留目录显式报告。配置发布失败可重试，不重复建 Agent、项目或凭证。
3. 由 `infrastructure/config.py` 和 `infrastructure/runtime/` 统一发布配置。用 BM 支持的 `BASIC_MEMORY_CONFIG_DIR` 指向配置目录。核实对应版本为何设置 `BASIC_MEMORY_HOME`、首次启动和 main 归档行为。若需要占位，用受控非业务空目录，绝不把 project 父目录当 fallback。独立模式的 main 归档后不得因 BM 启动再次登记归档目录。保留未知顶层和有效项目的非托管字段，校验并替换受管路径、模式、默认值，隔离冲突或未知项目条目，不能让 BM 扫描未授权路径。shared 重建只用活动业务项目和空 main。
4. 将 `/v2/projects/config/sync`、映射读取、统计查询、搜索及重建调用按能力封装。优先使用能提供足够校验证据的公开接口。当前 `views.py` 对 SQLite 和 PostgreSQL 读取 `project(id,external_id,path)`，先保留受控只读适配，按版本与字段能力检测。禁止直接更新 BM 内部表。确认根路径、期望登记、内部 ID、外部 ID 一一对应，无重复或残留错误映射才清 pending。统计不可用需标未知，不能伪造零值。
5. 复查 `application/search.py` 和 Agent REST/MCP。先鉴权再访问根与引擎。映射过期时拒绝索引检索并提示同步，结果编号不一致拒绝整次请求。普通文件读取不触发全工作区修复。独立模式下验证人类兼容代理，shared 及 Agent 仍拒绝通用代理。
6. 验证首个管理员、普通注册及后续创建的所有项目均走同一规则。补首次启动中断、同卷重启、新增用户、归档恢复、配置发布中断的回归。引擎模式回切只用单独的隔离夹具演练。

**验收**　新建后只有 config、project 两个用户一级目录。新建、重启、切默认、重建索引均不改变目录。独立和共享两种模式分别检查实际 BM 配置及真实检索结果。

## 4. A 批第二部分 · 空环境重建与验收

### A3 复用首次初始化流程

不新增重置命令。检查 `cli.py`、`infrastructure/deployment.py`、`application/initialization.py`、`application/provisioning.py` 和注册调用链。把以下步骤写入部署手册，并在独立测试环境从零演练。

1. **隔离旧部署。** 选用全新空卷或独立空数据目录和空数据库。检查容器实际挂载、有效数据根及数据库目标。注意 `data_root()` 在新根为空时可能回退到旧挂载 `/var/lib/basic-memory-platform`。不要把旧卷同时挂进新实例，不删除已有卷，不在应用启动时自动清库。暂停原同步任务，避免客户端把旧目录回传。
2. **按部署模式初始化。** 首次向导模式用空目录运行 `memora`，不传与向导冲突的密钥、数据库或引擎模式覆盖值。按现有向导创建首个管理员、平台库及 shared 引擎库。另用独立临时根测试显式 isolated 配置，按仓库要求先对空平台库运行 `memora db upgrade`，再启动并注册。不要把两种部署配置混用。PostgreSQL 测试用独立可丢弃集群，不能复用同名旧库。
3. **核对目录。** 管理员和第二个新用户各自只有一个初始私有项目。验证 `users/<新User.id>/project/个人知识库/` 已存在，config 与 project 同级，用户目录没有 notes 和 projects。通过平台再建中文项目、共享项目和 Agent，检查生成的目录与登记。没有 BM 时仍允许本地笔记操作。
4. **安装并验证 BM。** 按现有后台流程安装固定测试版本，配置引擎并同步项目。核对共享空 main、真实项目映射及文件监听。写入合成笔记、附件和历史版本。保存本轮新生成的 ID 和内容摘要用于后续比对。
5. **验证持久化。** 用相同卷和相同数据库重启进程、重建容器。管理员能登录，不再次进入向导，不生成重复账号、项目、目录或新 UUID。模拟首次提交中断，沿用已有恢复逻辑重试，不覆盖未知部署。遇到旧目录、错误挂载或缺失部署凭据时停止并报告，不能自动清空或静默接管。
6. **建立同步。** 从新用户的实际 ID 取得相对路径，映射到 NAS 宿主机。新建同步任务，首次下行到空客户端目录并核对差异，再测试双向编辑。严禁将 config、数据库、共享引擎目录或整个 users 选为同步源。

**通过条件**　能在两个互相隔离的全新环境分别完成初始化。原实例重启时 ID 不变，第二次全新安装生成独立 ID。无需读取旧文件、复制数据库或填写旧项目映射。

### A4 前端与同步说明

- 建议新增只读人类接口 `GET /api/workspace/storage`。响应含本人相对同步根 `users/<User.id>/project/`、项目 ID、相对路径、目录状态和登记状态。区分 missing、conflict、ready 和 sync_pending。不得向通用 `project_payload`、Agent、MCP、管理概览、异常或日志添加绝对路径。宿主机映射没有可靠来源时只显示相对路径。
- 在 `frontend/src/api/contracts.ts`、`api/client.ts`、`state.ts`、`Projects.vue` 接入，提供复制和缺失提示。账号切换清空，过期响应丢弃，失败可重试。禁止客户端提交任意根路径。文案明确复制的是相对路径，整库同步包含归档和 Agent 项目。
- 更新 README、架构文档和首次部署手册。给出空环境重建、实际目录示例、持久卷核验和首次同步步骤。提示旧同步任务不能与新任务同时写。外部新增文件夹不自动创建项目。只下载与双向同步分别说明测试边界。

### A5 批次验收

固定一个真实 BM 版本完成空库初始化 → 注册 → 建库与写入 → 索引 → 重启 → 同卷重建容器 → 再次检索。另用空根演练初始化中断与重试。附目录、ID、文件摘要、映射对比和四种部署组合的实测情况，标明未验证项。

## 5. B 批 · 改名与外部目录异常

### B1 显示名与目录名分开操作

- 仅工作区所有者可操作，使用现有项目路由前缀，建议 `PATCH /api/workspace/projects/{project_id}/name`。请求含 name、显式 move_directory、预期版本及 request_id。服务端维护独立修订号，新增字段另建迁移，不复用授权版本。普通改名默认不动文件夹，界面展示现在和完成后的两个名称。Agent 私有项目名称沿用 Agent 生命周期约束，不能绕过 Agent 逻辑改变归属。
- 如果选择同步改目录，提示影响单库同步路径，预检占用、大小写变化和外部同步。采用可恢复任务，先冻结该项目入口并等待读写排空，停止相关监听，记录操作意图，同卷排他改名，事务更新名称、目录及映射状态，再登记、校验、恢复服务。仅大小写变化用任务独占的临时中间名。在 shared 下遵守实例锁顺序并提示引擎短暂停用范围。在项目改名任务中持久化源名、目标名、任务阶段及数据库版本。中断后核实两端目录和事务结果，未提交时复原原名，已提交时重试登记。归属不明、两端同时存在或出现新写入时停止，禁止覆盖。
- 同一请求重复提交返回原结果，旧版本或目标占用返回 409。原 ID、文件内容、权限、历史及默认关系不变。并发创建、归档、改名、写入、撤权和服务重启均需覆盖。

### B2 外部改名后重新关联

- 原目录缺失时禁止自动创建、自动扫描认领或按相似名称匹配。阻止 BM 重新生成空目录或将缺失目录解释为批量删除。服务端只列本人 project 下未被占用的直接子目录，排除归档、链接和非法项。用户确认具体原项目和候选项，客户端传短期候选 ID，服务端复验，禁止原始路径参数。
- 核实同工作区和该项目此前保留的文件摘要等归属证据。不能证明是原项目时，不把未知内容挂到已有 Agent 授权下，保留离线恢复路径。重新关联沿用 B1 的维护流程。测试其他用户、已绑定目录、候选过期、选择后目录被替换和 BM 离线。
- 若引擎会自动补目录或其监听无法安全暂停，先实现离线维护入口并报告在线操作未通过，不能用轮询猜测替代验证。

## 6. C 批 · BM 升级保护

### C1 候选版本与适配能力

1. 保留原 `basic-memory-runtime` 作为未设置新指针时的兼容环境。在部署级非同步目录为每个候选创建独立环境，使用最终路径创建 venv，不移动已创建的 venv。引擎专用活动指针以原子替换保存已验证的版本和受控环境 ID。指针存在但非法时拒绝启动引擎，不能误选旧环境。禁止复用平台 `releases/current.json`。
2. 统一 `runtime_python`、安装版本读取、API 启动、模型探测、重建 worker 和维护命令的解释器来源。安装候选不得改变当前环境，保护安装、索引、重启、平台升级及存储维护的互斥。临时端口、进程和配置完全分离，启动命令使用参数数组。核查 `manager.py` 的环境白名单、子进程退出与超时回收。
3. 预检先用合成双用户数据。跨版本测试用旧版本真实创建的临时库及其副本，重写所有绝对路径、配置、数据库连接和回环端口并核验，禁止候选实例写到原目录、原数据库或继承个人密钥。PostgreSQL 必须是单独可丢弃实例或测试库，不能与旧实例共用写目标。没有可验证的隔离条件就中止预检。
4. 明确适配能力和证据。读取有效配置，登记中文、空格及 Agent 前缀目录，按项目写读合成文件，检查项目路径与双编号，测试外部增改删、全文、向量、混合、重排及重建，检查旧文件、附件、元数据和索引变化。未启用的能力记录“不适用”及原因，未能实测记录“未验证”。安装包版本一致、HTTP 200 或 OpenAPI 存在都不足以放行。
5. 兼容记录至少按平台版本、BM 来源和目标版本、模式、数据库、操作系统及功能配置区分。PyPI 可安装列表不等于已验证列表。区分首次安装与升级，首次安装也要检查必要能力。引擎安装或启动失败时保留本地文件能力，索引失败明确报错，不越权或静默换项目。

### C2 切换、回滚与管理界面

- 用现有 `application/installations.py` 的任务模型扩展阶段，候选安装 → 能力验证 → 备份核验 → 停旧进程 → 切换 → 业务复验 → 完成或恢复。202 返回任务，状态持久化且禁止缓存，重复请求按幂等键处理，资源竞争 409。GET 不启动引擎。重启中断后报告阶段并按持久记录恢复，不能自动重放安装或迁库。
- 候选安装和预检期间保持现有本地读写。涉及正式库迁移的短切换窗口需明确显示维护范围，阻止与快照不一致的写入。按当前环境和版本生成可验证恢复点。预检失败不切换。切换失败先停止新进程，同时恢复旧解释器、兼容的库和配置、被改写的文件及映射，再验证旧版可用。若无法完整恢复，保持维护状态并显示恢复指引。没有恢复点禁止执行有迁移风险的切换。
- 管理员页面 `frontend/src/admin/Engine.vue`、`installation.ts`、`InstallProgress.vue` 显示运行版本、候选版本、兼容范围、最近验证结果及失败阶段。按现有 client 和 contracts 扩展。管理员限定，刷新、切页、断网重连、切账号、重复提交、后台失败和重启均回归。不得向普通用户暴露其他用户项目路径。
- 真实演练至少一组不同且明确记录的 BM 版本，以及一次切换后的失败恢复。使用仓库曾验证过的 1.1.0 作为可选基线，不能据此推定用户安装版本。只测一个版本时标记“跨版本未验证”，不得给该升级组合展示“已验证”。

## 7. 实施时使用的外部契约

- [BM 官方配置说明](https://docs.basicmemory.com/reference/configuration) 支持独立配置目录、结构化项目条目、路径和默认项目。对目标安装版本再核查，不能把未列明的环境变量行为当成长期承诺。
- [BM 官方 CLI 说明](https://docs.basicmemory.com/reference/cli-reference) 中的 `bm project move` 更新登记路径，文件由调用方搬运。不要同时让 CLI 和平台配置发布器竞争写同一配置。实际版本不存在该命令时不要调用。
- [BM 项目与文件夹](https://docs.basicmemory.com/concepts/projects-and-folders) 用于核对项目粒度。文档只说明设计依据，运行结果以候选版本实测为准。

## 8. 必测矩阵与失败判定

以下均待执行。测试文件名含“新增”的由实现者创建，复用仓库 unittest、Vitest 和真实集成入口。

| 验收项 | 建议文件 | 通过条件 |
| --- | --- | --- |
| T01 路径与约束 | 新增 test_storage_layout.py、test_architecture.py | 规范名与反例、同名跨用户、前缀、超长、保留名、Unicode、软链接、junction、路径替换、禁止散落拼接 |
| T02 数据库 | test_migrations.py、test_initialization.py | 空库建表、首个管理员、约束与外键、初始化中断重试。保留仓库既有历史修订测试 |
| T03 业务隔离 | test_app.py、test_workspace.py、test_scoped_search.py、test_shared_engine.py | 两用户、同用户两项目同路径、双 Agent、授权及撤销，详情、列表、历史、写删、预览、图谱、附件、导出、REST/MCP 和代理均不能串库 |
| T04 生命周期 | test_concurrency.py、test_manager.py | 重试不重复创建，默认切换不搬目录，归档恢复保留 ID，恢复不恢复已撤授权，缺失根不自动建空目录 |
| T05 全新重建 | test_initialization.py、新增 test_fresh_storage.py | 空目录建库、误挂旧卷、目标占用、凭据缺失、无权限、首次提交中断、同卷重启不重复初始化 |
| T06 BM 真实运行 | test_live_runtime.py、test_vector_engine.py、test_index_jobs.py | 中文路径、两用户同名项目、模式回切、路径登记、检索、向量重建和监听均有真实证据。保留原有引擎测试，新增全新目录实测 |
| T07 同步软件 | 新增手工验收记录 | 临时 NAS 测试目录和独立客户端只同步 project。初次下载、新建项目、修改、移动、附件、删除、双端冲突和重启可解释。无真实客户端时标未验证 |
| T08 改名与重新关联 | 新增 test_project_relocation.py | 只改显示名、改目录、大小写、原目录消失、未知目录、抢占、任务中断、拒绝跨用户认领 |
| T09 升级 | test_installations.py、新增 test_live_engine_upgrade.py | 旧环境可用，候选失败不污染，版本对实测，指针损坏、库已升级、切换异常、重启和恢复均可验证 |
| T10 前端 | frontend/tests/workspace.test.ts、installation.test.ts、新增项目存储测试 | 新用户同步根、复制路径、异常、禁用、重复提交、切账号和迟到响应。运行真实浏览器，刷新后状态正确 |
| T11 部署 | 新增临时集成记录 | SQLite 和 PostgreSQL 分别覆盖 isolated、shared。Linux 容器重建后同卷同路径，Windows 客户端中文目录可用。缺哪项写明哪项 |

A 批需 T01–T07、T10–T11 的相关部分。B 批增加 T08，C 批增加 T09，后批重跑前批关键回归。对每种模式记录成功、失败、跳过和未验证。某个组合未通过时不得把它标为支持。测试可模拟单个故障点，不能用模拟替代真实 BM、数据库、浏览器或同步软件验收。

**最小可人工复核场景**　甲乙各建“工作资料”，各写一份 `周报/本周.md`，分别含唯一标记。甲另建个人库、两个 Agent 和一个有显式成员的共享库。甲切默认，归档一个非默认项目，重启并用原卷重建容器。验证甲只搜到正确项目标记，乙数据逐字不变，撤权 Agent 看不到原共享文件，归档目录可恢复。用临时客户端修改一篇笔记，分别验证磁盘、平台读取、索引命中。升级后复做，核对同步根和相对路径完全相同。

## 9. 命令与证据

在仓库根目录使用独立虚拟环境。先确认测试变量均未指向真实部署。仓库检查脚本首次失败即停止，后续步骤必须标未运行，修复后从头重跑。以下为现有命令，新增测试文件要在创建后再运行。

```powershell
git status --short
git rev-parse --short HEAD
python --version
node --version
pnpm --version

# 首次在独立环境运行或依赖变化
python scripts/check.py --install

# 排查用，确保导入当前工作树
$env:PYTHONPATH = (Resolve-Path .\backend).Path
$env:PYTHONUTF8 = "1"
python -m unittest discover -s tests -p "test_migrations.py" -v
python -m unittest discover -s tests -p "test_shared_engine.py" -v
python -m unittest discover -s tests -p "test_storage*.py" -v

# 每批交付前
python scripts/check.py
git diff --check
git status --short
```

**单独启用真实 BM 测试**　新开测试终端，仅在临时父目录中安装明确版本的官方 BM。以下为 Windows 示例，变量 `$BmVersion` 设为本次待测确切版本。不要复制现有用户运行目录。`test_live_runtime.py` 会在指定根目录创建 integration-workspace。Linux 使用对应虚拟环境 bin/python。不同版本用不同临时根。

```powershell
$ErrorActionPreference = "Stop"
$BmVersion = "1.1.0"  # 示例基线，按本轮实测版本修改
$TestRoot = Join-Path ([IO.Path]::GetTempPath()) ("memora-test-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $TestRoot -ErrorAction Stop | Out-Null
$Runtime = Join-Path $TestRoot "basic-memory-runtime"
python -m venv $Runtime
if ($LASTEXITCODE -ne 0) { throw "创建临时环境失败" }
$BmPython = Join-Path $Runtime "Scripts\python.exe"
& $BmPython -m pip install "basic-memory==$BmVersion"
if ($LASTEXITCODE -ne 0) { throw "安装候选版本失败" }
$env:PYTHONPATH = (Resolve-Path .\backend).Path
$env:PYTHONUTF8 = "1"
$env:MEMORA_TEST_RUNTIME_ROOT = $TestRoot
try {
    python -m unittest discover -s tests -p "test_live_runtime.py" -v
    if ($LASTEXITCODE -ne 0) { throw "真实引擎测试失败" }
} finally {
    Remove-Item Env:MEMORA_TEST_RUNTIME_ROOT -ErrorAction SilentlyContinue
}
```

这只运行现有真实测试文件及后续加入该文件的测试，不代表已执行跨版本升级。实现 C 批时另写双版本夹具和完整命令，先断言两个解释器、数据库、端口及项目路径均隔离。PostgreSQL 参考 ADR-0009 的独立测试集群要求，先确认可丢弃，使用 `MEMORA_TEST_SETUP_POSTGRES_URL` 时会有建库操作。不得把连接串或令牌写进报告。真实同步客户端、Docker、PostgreSQL、模型不可用时，继续完成其余独立项，逐项标未验证及原因。

## 10. 分批交接与最终报告

给执行模型的续接提示词，按需要替换编号。

> 按全新安装执行，不开发旧数据迁移功能。读取 docs/任务计划/storage-bm-execution-plan.md 和上一轮交接记录，核对当前 diff 和测试证据。从尚未完成的编号开始，在临时数据中实现并验证该步骤。不要修改其他批次来绕过失败，不能把未运行的测试写成通过。按第 10 节回报，并明确下一步。

每步输出下表，避免长对话丢失关键约束。

| 字段 | 应填写内容 |
| --- | --- |
| 当前进度 | 基线提交、批次编号、已完成与下一项 |
| 实际变更 | 文件、入口、兼容行为、数据库修订、升级与回滚影响 |
| 执行证据 | 命令、退出码、通过数、失败数、跳过数、未执行原因；区分既有失败和本次回归 |
| 真实集成 | 平台和 BM 版本对、模式、数据库、系统、浏览器、同步工具，写明模拟边界 |
| 数据校验 | 文件和附件计数、内容差异、映射唯一性、权限负例、重启和恢复结果，不附用户内容 |
| 风险和下一步 | 未验证项、复现条件、能否开放该部署组合、恢复入口 |

### A3 交接记录（2026-12-21，基线 de2941f）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | A0–A2 已提交（de2941f）；本次完成 A3 复用首次初始化流程；下一项 A4 前端与同步说明。 |
| 实际变更 | 未新增任何命令、API 或迁移 —— A3 只补测试与文档。新增 `tests/test_fresh_install_drill.py`（19 个测试）；README 新增「全新部署演练手册」章节（六步：隔离旧部署、按模式初始化、核对目录、安装 BM、验证持久化、建立同步，含 `data_root()` 遗留目录回退警告与显式 isolated 的 `memora db upgrade` 流程），目录表新增对应跳转，ADR 索引补入 0013。无数据库修订，无升级/回滚影响。 |
| 执行证据 | `python -m unittest tests.test_fresh_install_drill`：19 通过、0 失败、0 跳过（23–30s）。全量 `unittest discover -s tests`（与 check.py 相同入口、PYTHONPATH=backend）：191 通过、0 失败、11 跳过。`ruff check` / `ruff format --check`：通过。期间发现并修复一次本次回归：drill 测试类在父进程调用 `configure()` 前未清理 `MEMORA_*` 环境变量，全量发现时被早导入模块（test_app）泄漏的变量干扰 —— 已按仓库既有 `patch.dict(os.environ)` + 显式 pop 模式修复；基线（stash 后）验证该失败仅由新测试引入且修复后消失。 |
| 真实集成 | 模拟边界：全部演练在 Windows 10 临时目录 + 临时 SQLite（`sqlite+aiosqlite:///`）中以 TestClient/子进程完成；向导模式用 `bootstrap_app` HTTP 演练（管理员登录 + 第二账号注册），显式模式用 `python -m memora.cli db upgrade` 子进程演练。未覆盖：真实浏览器向导、Docker、PostgreSQL（无 `MEMORA_TEST_SETUP_POSTGRES_URL`）、真实 BM 安装与 NAS 同步工具 —— 均未运行，不得标为已验证。 |
| 数据校验 | 两个隔离环境各自完成初始化且 ID 独立（admin/member id 不同、project UUID 集合不相交）；每账号恰好 1 个默认项目；用户根仅 `config/`+`project/`；初始目录 `project/个人知识库/` 存在且无 `notes/`、`projects/`；用户自身 config.json 的 `projects.main` 指向初始目录；shared 模式下 `shared-engine/config/config.json` 的 `main` 指向 `shared-engine/notes`；显式模式不生成 `deployment.json`/`setup.code`；向导交接（无覆盖项时）返回码 2 并提示浏览器初始化。重启持久化与中断恢复由既有测试（test_initialization、test_fresh_storage）覆盖，本次未重复演练真实容器重建。 |
| 风险和下一步 | 未验证项：① PostgreSQL 初始化组合（缺独立可丢弃集群，复现条件：设置 `MEMORA_TEST_SETUP_POSTGRES_URL` 后运行 test_initialization 的 postgres 用例）；② 真实 BM 安装 + 同卷容器重建 + 再次检索（A5 验收范围，需固定 BM 版本与 Docker）；③ NAS 同步工具实测（无同步客户端）。可开放组合：SQLite × isolated/shared 的临时演练环境。恢复入口：`configure()` 拒绝非空目录并要求还原 deployment.json，不自动清空。下一步进入 A4：新增 `GET /api/workspace/storage` 只读接口（仅相对路径）并接入前端四处文件。 |

### A4 交接记录（2026-12-21，基线 829a83b）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | A0–A3 已提交（A3 = 829a83b）；本次完成 A4 前端与同步说明；下一项 A5 批次验收。 |
| 实际变更 | 后端：`backend/memora/api/workspace.py` 新增 `GET /api/workspace/storage`（`workspace_storage_view`）——认证后取本人 Workspace，`projects.user_storage()`（模式无关）派生相对同步根 `users/<User.id>/project`，遍历 `list_active`+`list_archived`，逐项 `projects.project_root()` 分类目录状态（ProjectStorageMissing→missing / ProjectPathViolation→conflict / 其余 ready），ready 项做只读 `resolve_memory_id` 对比持久化 `memory_project_id` 得出 registered/unregistered；响应含 `user_id/sync_root/shared_engine/sync_pending/projects[]`（id、name、path、directory_status、registration、is_default、archived、hint），带 `Cache-Control: no-store`；异常项 hint 文本只含相对路径。前端：`contracts.ts` 新增 `WorkspaceStorage/WorkspaceStorageEntry` 类型；`client.ts` 新增 `storageUrl`；`Projects.vue` 用 `useResource` 加载，页底"同步根目录"面板支持复制相对路径（按钮文案"复制相对路径"，说明拼接 MEMORA_DATA_DIR、整库含归档与 Agent 项目、外部文件夹不自动建项目）、missing/conflict/待同步提示与重试；未改动 `project_payload`/Agent/MCP/管理概览/日志。文档：README「同步根目录」面板说明 + 演练手册第 6 步（旧同步任务不能与新任务同时写、只下载与双向同步的测试边界、外部新增文件夹不自动建项目）、架构文档 §1/§7 存储布局与相对同步根描述更新。无数据库修订，无升级/回滚影响。 |
| 执行证据 | 失败先行：新增 3 个后端测试先确认 404（404 != 200 / 404 != 401 / KeyError: 'projects'），再实现。`unittest tests.test_app.PlatformAuthTests`：31 通过、0 失败（新增 test_workspace_storage_reports_relative_paths_and_statuses、test_workspace_storage_flags_missing_directory、test_workspace_storage_requires_authentication_and_scopes_to_owner）；`unittest tests.test_architecture`：5 通过（路径拼接守卫覆盖新端点）；前端 `vue-tsc --noEmit` 无错误、eslint 通过、`vitest run` 10 文件 40 测试全过（新增 tests/storage.test.ts 3 测试：迟到响应丢弃、状态与提示、创建请求不含路径字段）。期间发现并修复测试自身缺陷：单测隔离运行时假设了"恰好 1 个项目"，全类运行时既有测试已建 7 个项目 —— 改为按名称/ID 定位条目，缺失演练改用新建空目录项目而非默认项目（默认项目已有内容不能 rmdir）。 |
| 真实集成 | 模拟边界：TestClient（Windows 10 临时目录 + 临时 SQLite）+ vitest jsdom-free 单元测试。未覆盖：真实浏览器操作（无浏览器环境）—— 复制按钮、面板交互仅经 vue-tsc/单测/模板类型检查验证，标未验证；NAS 同步工具实测仍无客户端；PostgreSQL 与 Docker 组合同 A3 未验证。 |
| 数据校验 | 响应断言：sync_root == `users/<uid>/project`，项目 path 前缀为 sync_root + "/"，path 全部唯一且无反斜杠；missing 演练（新建项目 → rmdir → 再取）报告 missing 且 path/hint 不含绝对路径、不含数据根前缀；response.text 不含数据根绝对路径、不含 "E:"/"C:"、不含 "\\\\"；未认证 401；admin/member 两侧 user_id 与 sync_root 互不相同（workspace 作用域）；请求 GET 无任何客户端路径输入。登记状态在引擎未运行时仍可读取（只读 registry 文件，不触发 ensure_api_server）。 |
| 风险和下一步 | 未验证项：① 真实浏览器复制与面板交互（无浏览器环境，复现条件：在可运行 Playwright/真实浏览器的环境打开 /app/settings/projects 核对复制与提示）；② NAS 同步实测（无客户端）；③ PostgreSQL/Docker 组合（同 A3）。安全隐患复核：`project_payload` 未改动（仍 pathless）；Agent/MCP/管理概览/异常消息/日志均未引入绝对路径；架构守卫 `test_paths_are_built_only_by_storage_objects` 强制相对路径只能由 UserStorage 属性 + relative_to 派生。可开放组合：SQLite × isolated/shared。恢复入口：storage 接口为纯只读，失败时前端"重试"重新拉取即可。下一步进入 A5 批次验收：固定真实 BM 版本做空库初始化→注册→建库写入→索引→重启→同卷重建容器→再次检索，另演练初始化中断与重试，附四种部署组合实测表（环境不可用项标未验证）。 |

### A5 交接记录（2026-12-21，基线 acf315c）

**版本固定**　basic-memory==1.1.0，安装于临时运行目录 `%TEMP%/memora-a5-runtime/basic-memory-runtime`（独立 venv，`pip install basic-memory==1.1.0`；`import basic_memory` 核对为 1.1.0）。测试经 `MEMORA_TEST_RUNTIME_ROOT` 注入，`test_app.py` 与新验收测试在各自临时数据根内做 `basic-memory-runtime` 目录联接（Windows junction，非管理员用 `mklink /J` 回退）指向该 venv。

**验收链路实测（SQLite × isolated，Windows 10，全部为临时目录/临时库/隔离引擎/合成笔记）**

新增 `tests/test_a5_acceptance.py`（子进程分阶段编排，等价"同卷重建容器"：同一数据根 + 同一 platform.db + 全新解释器进程）：

1. **seed 阶段**（空库初始化 → 注册 → 建库写入 → 索引）：全新空目录初始化 → 注册管理员 a5-admin@example.org 与成员 a5-member@example.org（2 用户、1 管理员）→ 双方各建同名项目"工作资料"（不同用户）并写入 `周报/本周.md`（含 `adminmarker:`/`membermarker:` 唯一标记与合成中文句"兽医给宠物看病。"），管理员默认库写入 `个人/园艺.md` → 双方 `/api/workspace/projects/sync` 均返回 `{"synced": true}` → POST `/api/workspace/vector-job`（full=true）轮询至 succeeded，向量 available、pending=0 → 索引后检索"兽医"命中 adminmarker 标记（引擎 30s 内出结果）→ 落盘 fixture.json（目录/ID/摘要/映射）→ 停引擎进程（冷启动前提）。
2. **restart 阶段**（同卷重建容器替代 → 再次检索）：全新进程读同一卷：仍是 1 管理员、无 setup.code、平台 2 用户 4 项目不变 → 管理员原凭据登录成功（ID 不变）→ 笔记 SHA-256 逐字不变 → root_path 与 memory_project_id 不变 → 再次检索"兽医"仍命中同一标记 → POST `/api/workspace/runtime/restart` 返回 `{"running": true}` 后第三次检索命中 → 映射对比：4 个项目映射完全一致，且两用户同名项目映射到不同引擎项目（UUID 断言不相等）→ 成员笔记摘要不变，管理员访问成员项目笔记返回 404（越界负例）。
3. **interrupt 演练**（空根初始化中断与重试）：空根 initialize 写入 deployment.json → 模拟发布中断（deployment.json → deployment.pending）→ `recover_publication` 返回 True 恢复 → 对已完成部署重复 initialize 抛 `OccupiedDatabase`（拒绝重建）→ 管理员 ID 不变、初始项目仍在 `users/<uid>/project/个人知识库`。

**目录、ID 与映射对比（fixture.json 实录，均为临时目录数据）**　数据根布局：`platform.db` + `users/<用户ID>/{config/basic-memory, project/<项目>}` + `users/<uid>/config/memora/runtime/vector-job.json`；管理员同步根 `users/f8d04706-04ff-4f48-8e9c-f76e9424b0c6/project`。管理员 `工作资料`（aa769c29-ea32-47d9-85ae-3a0bec5afd7d）→ 引擎项目 0ec02fba-4094-4647-a753-2b2045c36f58；成员同名 `工作资料`（c8bd3832-7e63-4be1-9edf-895a0a87dc71）→ 7b2bda65-ad61-4954-b05b-cc4270823c61（映射唯一、不冲突）；两个默认库映射 e0807095-… / d9e4423f-…。笔记摘要：管理员 `5065488d…16ce5`、成员 `841eaebb…147d9f`，restart 后逐字一致。引擎 memory.db（只读核对）：entity=2、search_vector_chunks=2、向量嵌入行=2，实体 permalink 含 `p-aa769c29-…/周报/本周`（中文路径经真实引擎登记）。vector-job.json 终态 succeeded（completed 2/2）。

**期间发现并修复的真实缺陷（失败先行）**　`backend/memora/infrastructure/index_jobs.py` `_last` 读快照无重试：Windows 上轮询 GET `/api/workspace/vector-job` 与索引任务 `_save` 的 `temp.replace` 并发时读到被替换瞬间的文件，抛 `PermissionError [Errno 13]`（首轮验收 78s 处复现）。按 `_save` 已有写侧重试模式补了读侧 5×0.05s 重试后全链路通过；该修复对非 Windows 无行为差异。

**执行证据**　`MEMORA_TEST_RUNTIME_ROOT=<临时运行根> python -m unittest tests.test_a5_acceptance`：2 通过（full 132.7s + interrupt）、0 失败。标准交付门禁 `python scripts/check.py`（未设 `MEMORA_TEST_RUNTIME_ROOT`）从头一次通过：ruff check / ruff format --check 通过，前端 lint / format / vitest（10 文件 40 测试）/ build 通过，unittest 全量 196 测试 OK、0 失败、13 跳过（gated 用例与验收演练按设计跳过）。期间一次手动直跑（未带 MEMORA_DATA_DIR 环境变量）曾误写仓库默认 `platform-data`：已从该临时库删除误建的 a5-admin 行与用户目录并还原（原有数据未动）；验收测试本身经 subprocess env 注入，不受影响。另跑带 `MEMORA_TEST_RUNTIME_ROOT` 的全量 `unittest discover`：FAILED (errors=3, skipped=6)，失败为 test_chinese_search.test_sqlite 与 test_live_runtime 两用例（均为 `sqlite3.OperationalError: unable to open database file`，系全量发现时早导入模块 ambient 环境变量的既有互相污染，与本次改动无关）；基线对照（stash 本次改动后同条件复跑）为 FAILED (errors=4, skipped=6)，多出的 1 项 test_app.test_live_indexed_search（junction 创建失败）已由本次 mklink /J 回退修复 —— 即本次改动在该条件下净改善 1 项、无回归。

**四种部署组合**　① SQLite × isolated：本轮实测（验收链路 + 全部基线门禁，上表）。② SQLite × shared：实测（test_shared_engine 以真实 BM 1.1.0 跑通 shared 引擎登记与检索；test_fresh_storage 覆盖 shared 布局）。③ PostgreSQL × isolated：未验证（无独立可丢弃 PostgreSQL 集群；复现条件：提供 `MEMORA_TEST_SETUP_POSTGRES_URL` 后运行 test_initialization / test_chinese_search 的 postgres 用例与验收链路）。④ PostgreSQL × shared：未验证（同上；另需 shared 引擎在 PostgreSQL 下的组合验证）。Docker 同卷重建容器：未验证（无 Docker 环境）；替代证据为本轮"同卷 + 同库 + 全新解释器进程"的 restart 阶段，但进程级重建不等价于容器重建（镜像、入口点、卷挂载、权限位未覆盖）。NAS 同步实测：未验证（无同步客户端）；README 演练手册第 6 步的同步边界说明仅经文档评审。

| 字段 | 记录 |
| --- | --- |
| 当前进度 | A0–A4 已提交（A4 = acf315c）；本次完成 A5 批次验收（真实 BM 1.1.0 验收链路 + 中断演练 + 四组合表 + 一处产品缺陷修复）；A0–A5 全部完成。 |
| 实际变更 | 修复 `backend/memora/infrastructure/index_jobs.py` `_last`：读 vector-job 快照时补 5×0.05s PermissionError 重试（Windows 写者 `temp.replace` 瞬间占用，与 `_save` 已有写侧重试对称；无 schema/接口/迁移变化，无升级/回滚影响）。新增 `tests/test_a5_acceptance.py`（seed/restart/interrupt 三阶段子进程编排 + fixture 断言，564 行）。`tests/test_app.py`：tearDownModule 先 `stop_workspace_apis` 再 10×0.5s 重试 cleanup（Windows 引擎进程退出后 memory.db 句柄延迟释放）。 |
| 执行证据 | 失败先行：验收首轮复现 `_last` PermissionError（78s 处），修复后 132.7s 全绿；`unittest tests.test_a5_acceptance` 2 通过 0 失败；标准门禁 `scripts/check.py`（无 runtime env）从头一次通过（ruff check/format + 前端 40 测试 + build + unittest 全量 196 测试 OK 0 失败 13 跳过）。带 runtime env 的全量 discover 存在既有失败（errors=3，与本次改动无关，基线同条件为 errors=4，本次净改善 1 项），已逐项标注；中断演练独立 300s 内完成。 |
| 真实集成 | 平台（工作树，基线 acf315c）× basic-memory==1.1.0（固定版本独立 venv）× SQLite（isolated 实测、shared 实测）× Windows 10。模拟边界：容器重建以"同卷同库全新进程"替代（无 Docker）；PostgreSQL 两组合未验证；NAS 同步工具未实测。 |
| 数据校验 | 2 用户 1 管理员 4 项目；两用户同名"工作资料"映射到不同引擎 UUID（唯一性断言）；笔记 SHA-256 重启前后逐字一致；向量任务 succeeded（completed 2/2）、引擎 memory.db 只读核对向量嵌入 2 行；越界负例（管理员读成员笔记 404）；初始化中断恢复后管理员 ID 与初始目录不变、重复初始化被 OccupiedDatabase 拒绝。未写入任何用户真实内容，全部合成笔记与临时目录。 |
| 风险和下一步 | 未验证项：① Docker 同卷重建容器（复现条件：容器环境挂同一卷跑镜像内平台，按验收链路复核 restart 阶段）；② PostgreSQL × isolated/shared（复现条件：提供 `MEMORA_TEST_SETUP_POSTGRES_URL` 独立可丢弃集群）；③ NAS 同步实测（复现条件：按 README 演练手册第 6 步接真实同步客户端）。未验证项均不得标通过。可开放组合：SQLite × isolated（验收链路实测）、SQLite × shared（基线实测）。恢复入口：初始化中断走 deployment.pending + `recover_publication`；引擎异常走 `/api/workspace/runtime/restart`；向量任务失败快照保留 error 与 stage 可续查。全部 A0–A5 批次完成；后续属运维操作（正式 NAS 重建、切换生产 BM、清空已有卷、发布），不在执行模型本次授权内。 |

### 复审修复记录（2026-12-22，基线 51aed0b）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 针对 A3–A5 复审的 3 个 P1、4 个 P2 修复；等待复审复核，暂不宣称 A0–A5 验收完成。 |
| 实际变更 | ① `tests/test_a5_acceptance.py`：seed/restart/interrupt 阶段先校验演练目录归属标记（父进程写入随机 token）、实际 `data_root()`、SQLite 数据库文件、isolated 引擎模式、无向导文件，校验通过前不 import app/session 也不执行迁移或注册；`_search_until` 每轮轮询都校验全部命中项的 `project_id`、不含另一用户标记、预期标记唯一，超时直接失败；`_index_job` 每轮严格核对任务 ID，只接受本次提交任务的成功状态；seed 保存全部项目 `root_path` 快照，restart 逐项比较；新增 4 个目录/库/模式/归属不一致时零写入反例测试，以及 4 个轮询断言反例测试（提前返回其他项目/禁止标记、错认其他任务成功等）。② `backend/memora/api/workspace.py`：缺失目录提示改为暂停同步、检查挂载、恢复原目录及原始文件，不再引导新建空文件夹或删除登记重建；归档项目登记状态改为 `archived`（不参与待同步展示）；存储视图用一次 `resolve_project_bindings()` 批量解析登记表，不再逐项目读取。③ `frontend/src/Projects.vue`、`contracts.ts`：归档项目不再显示待同步；补充 `@vue/test-utils` 与 `happy-dom` 开发依赖（仅测试用，分别提供 Vue 官方组件挂载/交互工具与轻量 DOM 环境，均为活跃维护的开源项目，随 `pnpm-lock.yaml` 锁定），重写 `frontend/tests/storage.test.ts` 为真实组件挂载测试（归档/缺失渲染、创建请求不含路径、复制相对路径与失败提示、存储接口错误与重试、账号切换中止旧请求并丢弃迟到响应）。④ `README.md` 修正遗留目录回退条件（`setup.code` 不算安装痕迹）、初始化中断需重新提交触发恢复、缺失目录恢复指引、归档状态说明，并补充前端测试依赖用途；删除部署手册中"任何误挂载都会启动失败"的绝对化承诺，改为区分报错条件与遗留部署可能被自动加载；`docs/功能文档/architecture.md` 同步存储视图登记状态。 |
| 执行证据 | `python scripts/check.py`：ESLint / Prettier / vue-tsc / Vite 构建通过；Vitest 10 文件 43 测试通过（storage.test.ts 6 测试）；Ruff check/format 通过；unittest 全量 206 测试通过、13 跳过、0 失败（新增 10 个测试）。`npx pnpm@11.25.0 install --frozen-lockfile --ignore-scripts` 通过，确认锁文件与 CI 的 pnpm 11.25.0 兼容。`tests.test_a5_acceptance.A5DrillIsolationTests` 4 测试通过（确认参数目录与环境目录/数据库/引擎模式/归属不一致时零写入）；`A5DrillAssertionTests` 4 测试通过（轮询提前返回其他项目、禁止标记或错误任务状态时直接失败）。 |
| 真实集成 | 本轮未重跑真实 BM 1.1.0 全链路验收（未设置 `MEMORA_TEST_RUNTIME_ROOT`）；Docker 同卷重建、PostgreSQL 两组合、NAS 同步、真实浏览器交互仍未验证，原交接记录中的真实 BM 证据保留但需重新执行验收链路复核。 |
| 数据和隔离 | 所有新增测试仅使用临时目录、临时 SQLite 与合成数据；A5 演练零写入反例确认环境指定的其他目录保持空。 |
| 风险和下一步 | 复核修复后重新执行标准门禁与固定版本真实 BM 验收；通过前不将 A0–A5 标记为全部验收完成。 |

### B1 交接记录（2026-12-22，基线 8bb77d0）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 基线 8bb77d0；本次完成 B1（显示名与目录名分开操作）及 T08/T10 对应测试；下一步 B2（外部改名后重新关联）。 |
| 实际变更 | 后端：新增迁移 `0009_project_relocation.py`（未改已发布迁移）：`project.revision`（独立于 `permission_version`）与 `project_rename_task` 持久化源名、目标名、源/目标/临时目录、阶段、期望/实际修订号、目录清单与结果；迁移支持降级。`ProjectService` 新增改名流程：仅 owner 路由 `PATCH /api/workspace/projects/{project_id}/name`（`name`、显式 `move_directory`、`expected_version`、`request_id`）；默认只改显示名，显式选目录时依次执行占用/大小写/跨用户预检、同卷排他改名、清单校验、事务更新名称/目录/映射/修订号/Agent 名称、发布登记并按原运行状态恢复引擎；仅大小写用任务独占临时中间名；任务阶段为 prepared/directory_moved/committed/completed/rolled_back/blocked，重复提交返回原结果，旧版本或占用返回 409。`recover()` 处理持久任务：未提交复原原目录，已提交重试登记，两端同时存在/归属不明/新写入进入 blocked 且禁止覆盖。读写入口（笔记、搜索、概览、存储视图、管理概览、Agent 本地与索引检索）统一经 `project_gate` 排空，搜索等批量入口按项目 ID 排序取多锁避免死锁。前端：`Project.revision` 契约；`Projects.vue` 增加改名称表单、当前/完成后名称展示、默认不动目录与目录移动/大小写/共享引擎短暂停用/单库同步路径/外部同步/占用警告；提交中禁用、404/409 等错误留在表单、同签名重试复用 `request_id`、账号切换/卸载后丢弃迟到响应。 |
| 执行证据 | 失败先行：先新增 `test_overview_waits_for_project_gate` 与 `test_search_waits_for_project_gate`，确认逻辑未加门时 `pending.done()` 为 True（2 失败），实现后通过。`PYTHONPATH=backend PYTHONUTF8=1 .venv/Scripts/python.exe -m unittest discover -s tests -p "test_project_relocation.py" -v`：23 通过、0 失败、0 跳过。`python scripts/check.py`：退出码 0；Ruff check/format、前端 lint/format/vue-tsc/Vitest（10 文件 48 测试）/构建通过，unittest 全量 240 项（227 通过、13 跳过、0 失败）。未删除测试、未关闭规则、未修改 BM 源码或已发布迁移。 |
| 真实集成 | 隔离边界：全部新增测试使用新建临时目录、临时 SQLite、隔离 `ProjectService` 与合成笔记；未接真实 BM 引擎进程、真实 NAS/同步客户端、Docker、PostgreSQL 或真实浏览器。前端组件交互经 happy-dom/Vitest 验证；真实浏览器刷新后状态未验证。复核搜索/概览门控时以内存运行时桩与临时库验证排空顺序。 |
| 数据和隔离 | T08 覆盖：只改显示名保持 ID、文件内容、权限版本、历史、默认关系与目录；显式目录改名更新 root/登记/内容；仅大小写经临时中间名；原目录消失阻止且不重建；未知/已占用目标与跨用户抢占被拒；任务中断未提交复原、已提交重试登记、两端/未知/新写入进入 blocked；并发创建/归档/改名/写入/撤权/重启与 shared `coordinate()` 顺序。T10 覆盖：新用户同步根相对路径与复制、存储错误与重试、缺失/归档状态、提交禁用与重复提交不重复发请求、冲突后重试复用 `request_id`、切账号卸载后丢弃迟到响应。 |
| 风险和下一步 | 未验证项：① 真实浏览器打开项目页执行重命名、强制刷新后状态（复现条件：可用浏览器/Playwright 环境打开 `/app/settings/projects`）；② 真实 BM 1.1.0 引擎下停止监听→改名→重登记的完整链路（本轮仅隔离引擎状态桩）；③ NAS 同步工具实测、Docker 同卷重建、PostgreSQL isolated/shared 组合（与前批相同环境限制）；④ `project_rename_task` 记录的是平台数据库内的项目修订号与任务阶段，未引入独立 schema 版本列，若后续要求跨 schema 恢复需另建迁移。恢复入口：`ProjectService.recover()` 按任务阶段与目录清单决定复原/重试，blocked 任务保留现场并需人工核实两端目录；界面失败保留表单与错误信息。补充：同步更新 `docs/功能文档/architecture.md`、`README.md` 与 `docs/decisions/0014-project-rename-relocation.md`；移除未使用的 `owner_access` 与测试内 lint 例外，新增账号切换时关闭旧改名表单的回归测试。可开放组合：临时 SQLite × isolated/shared 的 B1 功能路径；不得将上述未验证项标为通过。 |

### B1 复审修复记录（2026-12-22，基线 8bb77d0）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 针对 B1 复查发现的 5 个 P1、2 个 P2 全部修复并补回归测试；B1 仍待真实浏览器与真实引擎验收，暂不宣称验收完成。 |
| 实际变更 | ① blocked/未决迁移任务不再发布到 BM 配置：`_publish_all` 跳过 blocked 任务项目并保持 `sync_pending`；`rename_task_pending` 在人类 `project_access`、Agent `scope`/索引搜索、用户 scoped search、概览和管理概览中统一拒绝或跳过，避免异常目录被当作原项目读取。② 锁序统一：`save_settings` 改为 coordinate → workspace lock → index lock；`vector_status` 在项目门前读取索引快照；`IndexService._run` 先按 Workspace 排序取工作区锁再取维护锁；改名目录迁移始终持有 `index_maintenance`（原引擎离线也持有），仅按 `was_running` 决定提交后是否恢复。③ `project_directory_state` 改用目录实际条目名判断大小写改名两端，Windows 仅大小写中断恢复不再误判 blocked。④ 移动后提交前复验源目录保持缺失、目标清单不变；committed 任务重复请求与重试前统一复验目标清单，外部写入会转为 blocked。⑤ `rename_project_directory` 在 POSIX 使用 `mkdir(target)` 原子占位后 rename，Windows 依赖 rename 不覆盖语义；避免 Linux 预检查与 rename 之间覆盖空目标。⑥ 改名路由把 `ProjectStorageMissing` 映射为 409 并复用目录恢复提示。 |
| 执行证据 | 新增回归：blocked 任务发布隔离、blocked 项目入口 409、并发改名/设置/向量状态无死锁、离线仍取维护锁、Windows 大小写改名中断恢复、移动后源目录重建阻止完成、提交后发布失败保持 committed 可重试、提交后目标新增写入阻止重复请求、committed 重试外部写入阻止、目录缺失 API 409。`tests/test_project_relocation.py`：34 通过、0 失败。`python scripts/check.py`：退出码 0；ESLint/Prettier/vue-tsc/Vite 构建通过，Vitest 10 文件 48 测试通过，Ruff check/format 通过，unittest 全量 240 项（227 通过、13 跳过、0 失败）。此前交接中“229 通过”是测试总数表述，已按 227 通过 + 13 跳过更正。 |
| 真实集成 | 仍仅使用临时目录、临时 SQLite、隔离服务与合成笔记；未重跑真实 BM 1.1.0 改名链路、真实浏览器刷新、Linux/Docker、PostgreSQL 两种模式和 NAS 同步。POSIX `mkdir` 原子占位路径未在 Linux 实测（仅代码审查与 Windows 分支测试），不得标为已验证。 |
| 数据和隔离 | 断点场景断言：blocked 任务不进入 BM 配置；源目录外部重建时目标内容保留且任务 blocked；提交后目标新增文件阻止 completed；大小写中断恢复保留原内容；并发锁测试在超时内完成。 |
| 风险和下一步 | 未验证项：真实 BM 引擎停监听/重登记、真实浏览器刷新、Linux/Docker 同卷 rename、PostgreSQL isolated/shared、NAS 同步。恢复入口仍为 `ProjectService.recover()`；blocked 任务保留现场，需人工核实目录两端后处理。完成后按建议进入 B2。 |

### B1 第二轮复审修复记录（2026-12-22，基线 8bb77d0）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 针对第二轮复审的 4 个 P1、3 个 P2 全部修复并补回归测试；B1 继续待真实浏览器/真实引擎验收，暂缓进入 B2。 |
| 实际变更 | ① 普通发布统一排除所有未决阶段（prepared/directory_moved/committed/blocked），`_publish`/`_publish_all` 增加受控 `include_project_ids` 仅允许迁移登记流程发布已完成复验目标；`_synchronize_locked` 遇到其他未决任务时保持 `sync_pending` 并返回失败，避免手动同步误清 pending。② 改名入口在项目锁内查询项目级未决任务，使用新 `request_id` 也不能继续移动 blocked 项目。③ 目标目录与当前目录相同时按显示名修改（或原结果）处理，不再创建会因源目录必须消失而 blocked 的文件系统任务。④ `directory_entry_names` 枚举全部等价条目，多个同名/Unicode 等价目录同时存在时判 invalid/blocked，避免遍历顺序误判。⑤ `completed` 重复请求直接返回原结果快照，不再因完成后的正常笔记新增返回 409；`committed` 才做完整性复验。⑥ Agent `memory_errors` 将 `ProjectRenameBlocked` 映射为 409，覆盖 REST/MCP 共用错误边界。⑦ POSIX 改用 `renameat2(RENAME_NOREPLACE)`，不支持时安全拒绝，不再使用 mkdir+rename 窗口。 |
| 执行证据 | 新增回归：committed 目标外部写入后普通发布仍排除项目且手动同步保持 pending、新 request_id 不能移动 blocked 项目、同名目录移动仅改显示名、Unicode 等价目录并存阻断恢复、completed 重放返回原快照、Agent blocked 映射 409。`tests/test_project_relocation.py`：39 通过、0 失败。`python scripts/check.py`：退出码 0；ESLint/Prettier/vue-tsc/Vite 构建通过，Vitest 10 文件 48 测试通过，Ruff check/format 通过，unittest 全量 245 项（232 通过、13 跳过、0 失败）。 |
| 真实集成 | 仍仅使用临时目录、临时 SQLite、隔离服务与合成笔记；真实 BM 1.1.0 改名链路、真实浏览器刷新、Linux/Docker、PostgreSQL 两组合、NAS 同步未验证；POSIX `renameat2` 分支仅代码审查与 Windows 分支测试，Linux 未实测。 |
| 数据和隔离 | 断言未决项目不进入配置、目标外部内容保留、blocked 项目新 request 不改变现场、同名移动不触碰目录、Unicode 等价目录不误判 completed。 |
| 风险和下一步 | 未验证项同前；`renameat2` 在目标 Linux 文件系统/内核的可用性需实测，不支持时应安全拒绝。完成这些验收后再决定是否进入 B2。 |

### B1 第三轮复审修复记录（2026-12-22，基线 8bb77d0）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 针对第三轮复审的 3 个 P1、1 个 P2 全部修复并补回归测试；B1 仍待真实引擎/浏览器验收，暂缓进入 B2。 |
| 实际变更 | ① `directory_manifest` 的 `os.walk` 使用 onerror 立即抛错，任何目录扫描失败都不再生成不完整清单；恢复验证遇到扫描错误转 blocked。② 启动前发布沿用当前受控迁移的 `publication_include()` 上下文（`publish_before_start` 传入 `include_project_ids`），普通发布仍排除所有未决任务；避免引擎启动前再次发布移除刚迁移项目。③ `_synchronize_locked` 支持仅放行 include 集合，跳过其他未决项目而不是整体失败；B 迁移可在 A blocked 时独立登记，完成后的 B 可读取，A 保持隔离。④ 新增 `StorageCapabilityUnavailable`/`ProjectRenameUnsupported`：原子排他改名能力不足时区分于目标占用，确认源目录完整未移动则回滚为 rolled_back 并返回明确 409。 |
| 执行证据 | 新增回归：目录扫描不可读时不完整清单阻止恢复、启动前发布携带当前迁移授权范围、同工作区 A blocked 时 B 改名仍成功且 B 可读、文件系统不支持原子排他改名时安全回滚。`tests/test_project_relocation.py`：43 通过、0 失败。`python scripts/check.py`：退出码 0；ESLint/Prettier/vue-tsc/Vite 构建通过，Vitest 10 文件 48 测试通过，Ruff check/format 通过，unittest 全量 249 项（236 通过、13 跳过、0 失败）。 |
| 真实集成 | 仍仅使用临时目录、临时 SQLite、隔离服务与合成笔记；真实 BM 1.1.0、真实浏览器、Linux/Docker、PostgreSQL、NAS 未验证；Linux renameat2、真实引擎启动前发布边界仅代码与受控测试，未做真实进程验收。 |
| 数据和隔离 | 断言扫描失败阻止 completed/发布；blocked 项目 A 不进入 B 的发布；B 改名后 B 文件可读、A 仍隔离；能力不足时原目录与笔记保持可读；未决任务保持 `sync_pending`。 |
| 风险和下一步 | 未验证项同前；真实 BM 环境下的启动前发布和 renameat2 行为需补实测。B1 继续待验收，验收通过后再进入 B2。 |

### B1 第三轮复审后的三项修复（2026-12-22，基线 8bb77d0）

| 字段 | 记录 |
| --- | --- |
| BM 路径登记 | 在 Windows 临时 SQLite 环境复现 BM 1.1.0 在线移动返回 503。仅同步配置会留下原登记路径。新增迁移 `0010_rename_binding` 持久化已核验的 UUID，通过 BM API 更新路径并核对原 UUID。请求超时后按 UUID 和实际路径恢复，原工作区优先重试，防止配置同步提前删除登记。 |
| 提交与回滚 | 在事务提交前、重新登记及开放访问前核实源、目标和临时位置。清单包含目录身份及文件摘要。源被重建、目标出现新文件、原子排他移动失败且源被替换时保留现场，转为 `blocked` 并隔离。即使替换目录的内容与原目录完全相同，也不能自动恢复授权。 |
| 兼容性 | 在临时 SQLite 演练 `0009 → 0010 → 0009 → 0010`，保留原任务记录。旧版未决任务若没有目录身份证据，须人工核实。已登记的停机引擎会短暂启动以更新路径，完成后恢复停机。 |
| 集成复现 | 使用临时安装的 BM 1.1.0，将 `MEMORA_TEST_RUNTIME_ROOT` 指向含 `basic-memory-runtime` 的测试目录，执行 `python -m unittest discover -s tests -p test_relocation_live.py -v`。两个模式分别使用临时平台库、引擎库和合成笔记，验证进程重启、平台项目 ID、BM UUID、文件摘要、读取、重复提交与索引检索。 |
| 执行证据 | `python scripts/check.py` 退出码 0。前端检查与构建通过，Vitest 48 项通过。Ruff 检查与格式通过。后端 258 项中 243 通过、15 跳过、0 失败，涵盖 50 项迁移回归。默认跳过的两项真实 BM 迁移测试另行执行，最终 2 通过、0 跳过、0 失败。 |
| 剩余风险 | 已登记的 shared 引擎停机后再次改名时曾返回一次 503。单独跟踪和随后两种模式的完整复测均通过，原因未定位。真实浏览器刷新、NAS 同步工具、Linux/Docker、PostgreSQL 组合仍未验证。外部写入和不支持原子改名的失败路径通过故障注入验证。未操作正式数据或部署环境。 |

最终同步更新 ADR、架构说明、README、运维手册和版本兼容记录。交付范围为代码、测试、文档、隔离演练和证据。正式 NAS 重建、切换生产 BM、清空已有卷及发布均为独立运维操作，不属于执行模型本次授权。

### B2 交接记录（2026-12-22，基线 df225de）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 基线 df225de（B1 已提交）；本次完成 B2「外部改名后重新关联」、T08 新增矩阵与前端确认流程，标准门禁通过。真实 BM 1.1.0 在线重新关联尚未复验，因此在线操作不标记通过；下一步为真实 BM/浏览器补验与复核。 |
| 实际变更 | 新增迁移 `0011_project_reassociation`（未改已发布迁移）：`project_ownership_evidence` 保存项目目录名与完整清单，`project_reassociation_candidate` 保存 5 分钟一次性候选 ID，`project_rename_task` 增加 `operation`/`candidate_id` 与约束；支持降级。仅在项目创建/首次部署、初始化、人类笔记创建/更新及 Agent 授权笔记写删等可信检查点记录或刷新证据，读取、搜索、导出不刷新。`GET /api/workspace/projects/{project_id}/reassociation-candidates` 仅列所有者本人工作区下未被占用的直接真实子目录，排除归档/删除项目和未决任务占用、符号链接/联接点、非法名称、重复目录键及清单不一致项；只返回 `candidate_id`、目录名、过期时间。`POST /api/workspace/projects/{project_id}/reassociate` 使用严格模型，仅接受 `candidate_id`、`expected_version`、`request_id`，禁止原始路径；在 Workspace 锁、项目门和索引维护互斥内复验候选、清单、原目录仍缺失、占用与绑定状态，不移动文件，创建 `reassociate` 持久任务并沿用 B1 的提交、登记、恢复与审计流程。原目录缺失不自动创建、不扫描认领、不按相似名称匹配；无法证明归属的未知内容不挂到已有 Agent 授权下；已绑定或已登记目录缺失时拒绝发布引擎配置并保持工作区待同步；BM 离线时保留 `committed` 并可由同步重试绑定。前端 `Projects.vue` 在缺失目录行提供「重新关联」，明确显示原项目与相对目录，必须选择候选后以候选 ID 提交；候选为空仅提示离线恢复；409 清空候选并允许重新查找，503/断网保留候选与 `request_id` 重试，卸载或切换账号中止请求并丢弃迟到响应。同步更新 README、架构说明与 ADR-0014。 |
| 执行证据 | `PYTHONPATH=backend PYTHONUTF8=1 .venv/Scripts/python.exe -m unittest tests.test_project_relocation`：63 通过、0 失败、0 跳过（96.354s，含 B2 新增 13 项）。`python scripts/check.py`：退出码 0；ESLint/Prettier/vue-tsc/Vite 构建通过；Vitest 10 文件 54 项通过（`storage.test.ts` 新增 6 项 B2 交互测试）；Ruff check/format 通过；unittest 全量 271 项（256 通过、15 跳过、0 失败，243.265s）。临时 SQLite 演练迁移 `0010 → 0011 → 0010 → 0011` 成功，表、列与版本号均恢复/重建。`git diff --check` 无空白错误；未删除测试、未关闭规则、未修改 BM 源码或已发布迁移。 |
| 真实集成 | 隔离边界：全部新增/修改测试仅使用新建临时目录、临时 SQLite、隔离 `ProjectService` 与合成笔记；未运行真实 BM 1.1.0 进程、真实浏览器、NAS/同步客户端、Docker 或 PostgreSQL，未设置 `MEMORA_TEST_RUNTIME_ROOT`。前端经 happy-dom/Vitest 挂载验证，未做真实浏览器刷新与账号切换操作。真实 BM 是否会补目录、能否安全暂停监听及其在线重新关联行为均未验证，故在线操作不标通过；已验证的离线路径为无运行中引擎时完成提交及登记失败保留 `committed` 后重试。 |
| 数据校验 | T08/B2 断言覆盖：外部改名后凭保存证据重新关联并保留项目 ID、BM 绑定与文件摘要；未知目录/内容不列出、不认领、不进入已有 Agent 授权；占用/归档/链接/非法名称与跨用户、跨项目候选被拒；候选过期、选择后目录被替换均拒绝且不改项目；原目录缺失不重建、不误判批量删除；已绑定目录缺失时拒绝发布配置且不改变文件或绑定；BM 离线失败后重复请求沿用原任务恢复绑定；严格 API 拒绝原始路径参数。所有验证仅使用合成内容，未读取或改动用户真实数据、NAS 或正式部署配置。 |
| 风险和下一步 | 未验证项：① 真实 BM 1.1.0 在线重新关联（含自动补目录/暂停监听边界，复现条件：临时安装 BM 1.1.0 并设置 `MEMORA_TEST_RUNTIME_ROOT` 运行真实迁移测试）；② 真实浏览器刷新、重复提交与切账号；③ NAS 同步、Linux/Docker、PostgreSQL 的 B2 组合。风险：证据清单包含根目录 inode 与全部文件哈希，若在线 BM 在证据刷新后写入元数据可能使候选不可列出或返回 409，需在真实 BM 复验时确认刷新时机；过期/已消费候选记录当前保留在库中，建议后续增加清理。恢复入口：`ProjectService.recover()`、`synchronize()` 重试未决绑定、界面「重新查找候选」及离线恢复提示；blocked 任务保留现场需人工核实。下一步优先补真实 BM/浏览器验收，不将未验证项标为通过；本环境未执行提交或推送。 |

### B2 复审修复记录（2026-12-23，工作树基于基线 df225de，未提交）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 针对第四轮复审（暂不通过）的 4 个 P1、2 个 P2 缺陷全部修复并补回归测试；基线 df225de 上的未提交 B2 工作全部保留。修复顺序按复审建议：归属安全 → 启动与恢复 → 真实引擎兼容 → 任务协调 → 前端状态。真实 BM 1.1.0 在线复验仍未执行，不标记通过。 |
| 实际变更 | ① 归属安全（P1）：`project_root` 在返回前核对证据清单记录的根目录设备号/文件标识，不一致即写 `directory_replaced` 隔离并抛 `ProjectQuarantined`；人类 `project_access` 与 Agent `AgentMemory` 写路径全部经过该检查，被隔离项目对刷新证据、发布配置一律拒绝，409 提示不泄漏绝对路径。② 启动与恢复（P1）：`memora.app` lifespan 中 `prepare_engine`/`recover` 失败不再阻断启动，记录「启动阶段 %s 未完成，稍后重试」后继续装配管理 UI、认证、存储诊断、安装/更新/索引服务与恢复；引擎发布拒绝语义保持不变。③ 真实引擎兼容（P1）：刷新归属证据遇到引擎在线且已绑定时，要求 `_index_checkpoint_matches` 检查点（全部文件已观察、阶段空闲、`last_indexed_at` 有效、观察路径校验和/大小命中清单）且重扫清单与磁盘一致才更新证据，否则一次性记录 `pending_checkpoint_at` 并由 `finalize_ownership_checkpoint`/`finalize_pending_checkpoints` 在恢复流程完成，普通读取不放宽校验。④ 任务协调（P1/P2）：多项目已绑定目录缺失时逐项目门独立恢复，`_verify_registry` 允许被跳过项目按其登记源路径与原 UUID 保留引擎条目，协调登记保留全部原 BM UUID；`source_memory_project_id` 为空的已提交任务跳过上游绑定直接完成恢复；存储面板任务状态含 `operation`/`stage`/`retryable` 并可重试。⑤ 前端状态（P2）：目录状态统一经 `project_directory_state` 判定，Windows 大小写不敏感文件系统上的纯大小写外部改名按缺失处理并提供重新关联入口；新增刷新恢复与大小写改名回归。 |
| 执行证据 | `PYTHONPATH="backend;tests" PYTHONUTF8=1 .venv/Scripts/python.exe -m unittest test_project_relocation`：70 通过、0 失败（含新增归属隔离 2 项、索引检查点 2 项、多项目协调恢复 1 项、空源恢复 1 项、大小写改名 1 项）。`test_app.PlatformAuthTests`：33 通过；新增 `StartupResilienceTests`（目录缺失不阻断启动）通过。修复了顺序依赖失败：`test_missing_directory_keeps_workspace_pending_and_sync_is_recoverable` 原用 `rmdir + mkdir` 还原目录，新 inode 触发归属隔离导致后续发布拒绝（`publish.await_count == 0`），改为 `rename` 移出/移回保留目录身份。unittest 全量 279 项（264 通过、15 跳过、0 失败，285.737s）；`python scripts/check.py`（venv python）退出码 0：ESLint/Prettier/vue-tsc/Vite 构建通过，Vitest 10 文件 57 项通过，Ruff check/format 通过（backend/compat/tests/scripts），unittest 发现模式与全量一致。 |
| 真实集成 | 仍仅使用临时目录、临时 SQLite、隔离服务与合成笔记；真实 BM 1.1.0 进程、真实浏览器、NAS、Docker、PostgreSQL 未验证；检查点判定基于 BM 1.1.0 状态 API 语义的受控模拟，需真实引擎复验。 |
| 数据校验 | 新增断言覆盖：替换目录被隔离且人类/Agent 写均拒绝、清单不变、无绝对路径泄漏；检查点谓词对 phase/last_indexed_at/阶段/校验和/额外文件/空目录的精确判定；BM 改写后证据保持旧值直到检查点通过再更新；多项目缺失互不阻塞、原 UUID 保留、恢复后配置一致；空源已提交任务可恢复并在存储面板展示；纯大小写外部改名按缺失处理并可重新关联。所有验证仅使用合成内容，未读取或改动用户真实数据。 |
| 风险和下一步 | 未验证项同 B2 交接记录：真实 BM 1.1.0 在线重新关联与索引检查点时机、真实浏览器、NAS/Docker/PostgreSQL。隔离证据 `quarantined_at` 当前需通过恢复/重新关联流程解除，建议后续提供管理界面入口；过期候选记录清理仍待补。本环境未执行提交或推送。 |

### B2 验收收尾记录（2026-12-24，基线 a422df5）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 基线 a422df5（v0.0.2，B1/B2 已提交于 df225de/1e2ff1f）；本次完成 B2 验收收尾：真实 BM 1.1.0 在线重新关联与 blocked 隔离 live 场景通过，测试夹具兼容 macOS 临时路径；下一步进入 C1。 |
| 实际变更 | 仅测试与文档：`tests/test_relocation_live.py` 的 `run_mode` 解析临时根路径（macOS `/var` → `/private/var`）；`blocked_isolation` 创建项目断言改为 201，并在新建项目后重启 shared 引擎再检索（BM 1.1.0 对运行中引擎新登记项目不自动索引）；`tests/test_project_relocation.py` 的 `RelocationBase` 解析临时根路径。更新 ADR-0014 状态与后果、执行方案本记录。无产品代码、API 或数据库迁移变更。 |
| 执行证据 | `MEMORA_TEST_RUNTIME_ROOT=$PWD/platform-data PYTHONUTF8=1 PYTHONPATH=backend .venv/bin/python -m unittest tests.test_relocation_live.LiveRenameTests.test_isolated_dual_reassociation tests.test_relocation_live.LiveRenameTests.test_shared_dual_reassociation tests.test_relocation_live.LiveRenameTests.test_shared_dual_reassociation_background_first tests.test_relocation_live.LiveRenameTests.test_shared_blocked_project_does_not_block_others -v`：4 通过、0 失败、0 跳过（102.888s）。B2 单元测试类 `ReassociationTests`、`ReassociationApiContractTests`、`OwnershipEvidenceHookTests`、`OwnershipQuarantineTests`、`IndexCheckpointTests`、`EngineStartGateTests`、`SharedModeIndependenceTests`、`CoordinatedRecoveryTests`、`NullSourceRecoveryTests`、`CaseOnlyReassociationTests`：31 通过、0 失败、0 跳过（7.568s）。全量 `tests.test_project_relocation` 在 macOS 为 81 项中 33 errors + 1 failure，全部来自 B1 目录改名依赖的 Linux `renameat2` 在 macOS 返回 `ENOSYS`（平台能力限制，既有问题；B2 相关类均通过）。`PATH=$PWD/.tools/bin:$PATH .venv/bin/python scripts/check.py`：前端 ESLint/Prettier/Vitest/Vite 构建通过，Ruff check/format 通过；unittest discover 294 项中 5 failures、35 errors、17 skipped，均为 macOS 既有环境限制（33+1 项 B1 `renameat2`、2 项 `test_concurrency` 路径、3 项 `test_fresh_install_drill` `/var` 符号链接、1 项 `test_scoped_search` 全量顺序污染），与本次 B2 测试/文档改动无关；B2 相关测试全部通过。 |
| 真实集成 | 平台（基线 a422df5）× basic-memory==1.1.0（`platform-data/basic-memory-runtime` 独立 venv）× SQLite × macOS（Darwin）。B2 三个重新关联场景分别覆盖 isolated、shared、shared 后台恢复优先；blocked 隔离场景覆盖 blocked 项目 409 隔离、同引擎健康项目与新登记项目可检索、blocked 原 UUID 与任务阶段保留。所有测试使用新建临时目录、临时 SQLite 与合成笔记，未操作真实部署数据。 |
| 数据校验 | 三个重新关联场景断言保留平台项目 ID、BM 外部 UUID、文件 SHA-256、项目根路径、任务 `completed` 状态与双向检索；blocked 场景断言 blocked 项目目录访问 409、健康项目检索恢复、新项目 ThirdC 登记并可检索、blocked 项目 `memory_project_id` 与 `stage=blocked` 未变。未读取或改动用户真实数据、NAS 或正式部署配置。 |
| 风险和下一步 | 已知上游行为：BM 1.1.0 对运行中引擎通过配置同步新登记的项目不自动索引，需要引擎重启或显式索引接口；本次未改产品代码，仅将真实 BM 验收按重启引擎路径记录，后续可评估在登记新项目后触发索引。macOS 不支持 Linux `renameat2`，B1 目录改名在 macOS 安全拒绝（既有平台限制），Linux/Docker 同卷改名仍未验证。真实浏览器刷新、NAS 同步工具、PostgreSQL × isolated/shared 仍未验证。可开放组合：SQLite × isolated/shared 的 B2 重新关联路径（macOS + BM 1.1.0 实测）。下一步进入 C1（候选环境与适配能力预检）。 |

### C1 交接记录（2026-12-24，工作树基于基线 82f72c3，未提交）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 基线 82f72c3（v0.0.2）。本次完成 C1：候选环境、隔离预检、兼容记录与管理员只读接口；C2（切换、回滚、管理界面）未开始，未授权。 |
| 实际变更 | 新增 `backend/memora/infrastructure/runtime/environments.py`（`engine-runtime.json` 指针的原子读写与校验、活动环境解析、候选环境删除）、`infrastructure/runtime/preflight.py`（隔离引擎子进程、回环 embedding 夹具、沙箱环境清洗、目录复制、文本与 SQLite 引用重写、字节级复核）、`application/engine_preflight.py`（能力结果、`FeatureProfile`、双用户五项目合成沙箱、配置、登记与双编号、项目隔离、写读、外部增改删、重建、全文、向量、混合、重排、旧文件、附件和元数据检查、跨版本判定、PostgreSQL 可丢弃库路径、兼容记录存储）、`tests/test_engine_preflight.py`、`tests/test_live_engine_upgrade.py`。`project_storage.py` 增加 `RuntimeEnvironments` 与 `PreflightSandbox`；`packages.py` 统一经 `environments` 解析解释器和版本，新增 `install_candidate`；`manager.py` 增加 `candidate_reservation`、`install_candidate_locked` 和部署级更新互斥，并把部署级守卫移到任何存储访问之前；`application/updates.py` 与 `application/embedding.py` 统一解释器来源与互斥；`api/admin.py` 增加 `GET /api/admin/engine/compatibility`。无数据库迁移，无前端改动，未切换任何部署的引擎版本。 |
| 执行证据 | 复审修正后：`MEMORA_SRC=backend .venv/bin/python -m unittest tests.test_engine_preflight`：49 通过、0 失败、0 跳过（含真实 `python -m venv` 指针读写、未通过预检清理、损坏指针下嵌入服务、预检预留期间已运行引擎复用、能力归因等回归）。`tests.test_engine_preflight tests.test_live_engine_upgrade tests.test_manager tests.test_installations tests.test_updates tests.test_architecture tests.test_storage_layout tests.test_index_jobs`：121 通过、0 失败、2 跳过（未设置 live 环境时的跨版本用例）。`MEMORA_TEST_RUNTIME_ROOT=$PWD/platform-data MEMORA_TEST_ENGINE_SOURCE_ROOT=/tmp/bm100-venv MEMORA_SRC=backend .venv/bin/python -m unittest tests.test_live_engine_upgrade -v`：2 通过、0 失败、0 跳过（58.409s，isolated/shared 均 `verified=true`）。`PATH=$PWD/.tools/bin:$PATH .venv/bin/python scripts/check.py`：退出码 1；前端 ESLint/Prettier/Vitest/Vite 构建通过（10 个文件、57 项），Ruff check 与 format 通过；unittest discover 347 项中 5 failures、35 errors、19 skipped，全部为此前已记录的 macOS 环境限制（33 项 B1 目录改名 `renameat2` 返回 `ENOSYS`、2 项 `test_concurrency` 路径、3 项 `test_fresh_install_drill` 的 `/var` 符号链接、1 项改名并发、1 项 `test_scoped_search` 全量顺序污染），与本次改动无关；C1 相关测试全部通过。 |
| 复审修正 | 复审提出 1 个 P0 + 3 个 P1 缺陷，已在进入 C2 前修复并复测：P0 `environments._checked_environment_root` 原本拒绝 `venv` 在 macOS/Linux 下的 `bin/python` 符号链接，改为校验环境根目录与 `bin`/`Scripts` 目录不是符号链接、解释器落在其内且为文件；P1 `preflight_version()` 原本只在异常时清理候选环境，现对正常返回但 `verified=false` 的记录同样删除候选环境；P1 `EmbeddingService` 与 `IndexingService` 捕获损坏指针的 `RuntimeSelectionInvalid` 并转换为 `EmbeddingRuntimeUnavailable`（受控 409/`runtime_missing`）；P1 `ensure_api_server()` 在候选安装/预检预留期间复用已运行引擎，仅拒绝需要新启动进程的请求（`restart_workspace` 仍拒绝）。同时处理 P2：`reindex`、`vector_search`、`hybrid_search`、`rerank` 拆为独立能力并分别归因失败；`preflight_version()` 的 `active_environment`/`environment_version` 改为在线程执行；`manager.workspace_environment` 改为显式白名单；启动绑定失败后同步清理 `_api_processes` 与 `_ports`。`docs/功能文档/architecture.md` 的互斥窗口描述已与实现一致。 |
| 真实集成 | 平台（基线 82f72c3）× basic-memory==1.0.0（临时源环境 `/tmp/bm100-venv`，真实创建临时库）→ basic-memory==1.1.0（`platform-data/basic-memory-runtime`）× SQLite × macOS（Darwin）。isolated 与 shared 两种模式各跑一次完整跨版本预检，均 `verified=true`、`cross_version=true`，15 项能力全部 passed 或 not_applicable（rerank 因该环境未安装 litellm 记为 not_applicable 并附原因）。同版本对照（1.1.0 → 1.1.0）正确记录 `verified=false`、`cross_version=unverified`，没有被当成跨版本证据。所有沙箱均为新建临时目录，未读写真实部署数据。 |
| 数据校验 | 每个沙箱 2 个用户、5 个项目（含中文名、含空格名和 Agent 前缀目录），断言项目路径全部位于沙箱内、配置条目按路径唯一匹配且默认项目正确、双编号（内部 ID 与外部 UUID）唯一、跨项目检索只返回授权项目、外部增改删可被索引观察到、重建后 `notes=10`、向量 15/15 就绪、附件字节不变、旧笔记正文与前置元数据未被改写、源沙箱目录清单在预检后逐字节不变。兼容记录断言不含任何绝对路径，损坏记录被拒绝而不是猜测，记录上限 50 条并原子替换。 |
| 风险和下一步 | 未验证：PostgreSQL 路径已实现但本机无可用可丢弃实例（5432 端口关闭），未实测；重排（rerank）因 BM 1.1.0 运行环境未安装 litellm 记为不适用；Windows 未测；跨版本证据目前只有 1.0.0 → 1.1.0 一组。C1 只安装并验证候选，不切换活动指针；预检成功的候选环境保留在 `basic-memory-environments/` 供 C2 使用，预检失败则删除。尚无持久化预检任务、管理界面和前端兼容状态展示，这些属于 C2。不得据此对任意用户安装版本宣称“已验证”。 |

### C2 交接记录（2026-12-25，工作树基于基线 86acfb6，未提交）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 基线 86acfb6（C1 已提交）；本次完成 C2：C1→C2 衔接加固、受控切换任务模型与恢复点/自动回滚/维护阻断、管理员引擎管理界面、跨版本真实 BM 演练、文档与回归测试；工作树未提交、未推送，等待复审。 |
| 实际变更 | 后端：① C1→C2 加固：`manager._ensure_api_server` 把 `runtime_python(data_root)` 解析与 `_platform_update` 复检移入 `async with _install_lock:`；`environments._checked_environment_root` 增加 `not _is_link(layout.environments_root)`；切换只激活本次预检通过的确切 `CandidateEnvironment.environment_id`。② `manager.py` 增加切换维护状态、切换任务专属启动上下文、`install_execution` 锁与 `running_engine_keys`；维护窗口阻断引擎启动/重启/索引/平台升级与写入。③ 新增 `application/engine_recovery.py`：部署级恢复点（旧指针/旧环境标识、引擎配置、SQLite 在线备份、项目目录文件清单与字节、平台项目映射与 workspace 同步标记），创建后校验、恢复时复验、拒绝 PostgreSQL 等无可验证本地数据库快照的切换；恢复点目录 `engine-recovery/<job-id>/` 仅内部使用。④ 新增 `application/engine_switch.py`：持久化阶段「candidate_install → capability_verification → backup_verification → stop_old_process → switch → business_verification → completed / rolled_back / maintenance_blocked」，预检失败/升级 `cross_version=false` 不切换并删除候选，无恢复点拒切，切换后业务复验失败停止新进程并按恢复点恢复旧指针/解释器/配置/库/文件/项目映射并验证旧版可用，恢复不完整进入维护阻断并输出不含绝对路径或密钥的指引；重启后按持久记录恢复或阻断，绝不自动重放安装/切换/迁库。⑤ `application/installations.py` 扩展任务模型（阶段、失败阶段、中断阶段、候选环境 ID、pointer_switched、maintenance、recovery 状态与指引、幂等键）与恢复逻辑；`application/engine_preflight.py` 抽出 `run_preflight` 供切换复用并保持预检失败清理候选；`environments.py` 增加只读 `environment_status`。⑥ API：`POST /api/installation/{install\|upgrade}` 支持 `Idempotency-Key`/`idempotency_key`/`request_id`，202 返回任务、同键重复返回原任务、资源竞争 409；`GET /api/installation/job`、`GET /api/installation/local` 与新增 `GET /api/admin/engine/status` 仅管理员、响应 `Cache-Control: no-store`、不启动引擎/不访问外网且不由任务轮询调用；`GET /api/installation` 仅管理员、响应 `Cache-Control: no-store`，用于页面按需拉取 PyPI 发布列表；新增 `GET /api/admin/engine/status`（活动环境/指针损坏告警/维护状态/兼容上下文，仅管理员、只读、无绝对路径）；切换维护窗口阻断人类笔记写入、代理写入、Agent 写删与项目生命周期写入（409）。无数据库迁移，未修改已发布迁移或 BM 源码。前端：扩展 `api/contracts.ts`、`api/client.ts`、`installation.ts`、`admin/Engine.vue`、`InstallProgress.vue`，新增只读展示辅助 `engineStatus.ts`；展示运行版本、活动环境与指针损坏告警、候选版本、兼容预检记录与能力状态/原因、任务阶段/失败阶段/回滚与维护阻断/恢复指引；严格区分 PyPI 可安装列表与已验证列表，单版本或未实测组合标注「跨版本未验证」/「未验证」；提交带幂等键、加载/空列表/维护/轮询错误禁用、断网只重连不改任务状态、切账号/卸载清空并丢弃迟到响应。测试：新增 `tests/test_engine_switch.py`、`frontend/tests/engine.test.ts`，扩展 `test_installations.py`、`test_engine_preflight.py`、`test_manager.py`、`test_app.py`、`tests/test_live_engine_upgrade.py`、`frontend/tests/installation.test.ts`。文档：更新 README、架构说明、ADR-0002、ADR-0013 与本记录。 |
| 执行证据 | ① 标准门禁 `PATH=$PWD/.tools/bin:$PATH MEMORA_SRC=backend PYTHONUTF8=1 .venv/bin/python scripts/check.py`：退出码 1；前端 ESLint/Prettier/vue-tsc/Vite 构建通过，Vitest 11 文件 66 测试通过；Ruff check/format 通过；unittest discover 369 项中 307 通过、5 失败、35 错误、22 跳过（新增 19 项通过 + 3 项 opt-in live 跳过；40 项失败/错误均为 B2/C1 已记录的 macOS 环境限制：33 项 B1 `renameat2` ENOSYS、2 项 `test_concurrency` 路径、3 项 `test_fresh_install_drill` `/var` 符号链接、1 项改名并发、1 项 `test_scoped_search` 全量顺序污染；与本次改动无关）。② C2 定向回归：`unittest tests.test_engine_switch tests.test_installations tests.test_engine_preflight tests.test_manager tests.test_architecture tests.test_updates tests.test_app.PlatformAuthTests.test_installation_returns_immediately_and_is_observable tests.test_app.PlatformAuthTests.test_engine_switch_api_idempotency_permissions_and_no_side_effects tests.test_app.PlatformAuthTests.test_switch_maintenance_blocks_real_writes_and_reports_status tests.test_app.StartupResilienceTests`：113 通过、0 失败、0 跳过（5.042s）。③ 真实跨版本：`MEMORA_TEST_RUNTIME_ROOT=$PWD/platform-data MEMORA_TEST_ENGINE_SOURCE_ROOT=/tmp/bm100-venv MEMORA_SRC=backend PYTHONUTF8=1 .venv/bin/python -m unittest tests.test_live_engine_upgrade -v`：5 通过、0 失败、0 跳过（270.639s，含 C1 isolated/shared 预检与 C2 isolated/shared 受控切换成功 + isolated 失败回滚）。④ 前端单独命令：`pnpm run lint`、`pnpm run format:check`、`pnpm run test`（11 文件 66 测试）、`pnpm run check`、`pnpm run build` 均退出码 0。⑤ `git diff --check` 退出码 0；未删除测试、未关闭规则、未修改已发布迁移或 BM 源码、未操作正式部署/用户数据/NAS/密钥。 |
| 真实集成 | 平台（工作树，基线 86acfb6 + C2）× basic-memory==1.0.0（`/tmp/bm100-venv` 真实环境）→ basic-memory==1.1.0（`platform-data/basic-memory-runtime` 真实环境）× SQLite × macOS（Darwin）。isolated 与 shared 各完成一次真实受控切换成功路径；isolated 完成一次真实切换后业务复验失败回滚路径（注入点在真实新引擎启动并完成 registry 业务复验后：改写笔记/附件/配置、破坏平台项目映射，再触发业务复验失败）。每个演练使用全新临时数据根、临时平台库、临时引擎库、合成笔记与附件；两个真实 venv 复制到临时根的最终路径（旧版 `basic-memory-runtime`、候选 `basic-memory-environments/<UUID>`），候选安装步骤由测试注入真实候选环境而非访问 PyPI（预检、恢复点、切换、业务复验、回滚、旧版重启均为真实 BM 进程与真实 SQLite）。模拟边界：业务复验失败与文件/配置/映射改写为故障注入，非 BM 自身缺陷；真实 PyPI 下载安装未在 live 切换演练中执行（离线 `test_engine_preflight` 覆盖候选安装校验与失败清理）。 |
| 数据校验 | 成功路径断言：任务 `succeeded/completed`、`candidate_environment_id` 精确等于本次预检通过候选 UUID、指针选择该 UUID 与 1.1.0、旧环境保留、同步根/相对路径/项目根/平台映射不变、笔记与附件摘要不变、恢复点在成功后清理；shared 与 isolated 均通过。回滚路径断言：任务 `rolled_back`、失败阶段 `business_verification`、恢复状态 `restored`、维护解除、指针恢复为旧版 legacy 选择（1.0.0，无指针文件）、旧环境可启动并重新服务（索引检索命中、dashboard `runtime.running=true`）、笔记 SHA-256 与附件 SHA-256 逐字恢复、配置项目路径集合恢复、被破坏的平台项目映射恢复、同步根/相对路径/项目根不变；任务响应不含临时根绝对路径。单元测试额外覆盖：正常全阶段、幂等重复提交、409 互斥、损坏指针拦截、预检失败/跨版本未验证不切换且清理候选、无恢复点拒切、回滚失败维护阻断与安全指引、重启中断不重放及已切换指针按恢复点恢复、GET 不启动引擎/不访问外网、401/403 隔离、候选阶段保持运行引擎与本地写入、维护窗口写入 409。所有验证仅使用合成内容与临时目录。 |
| 风险和下一步 | 未验证项：① PostgreSQL × isolated/shared：本机无可丢弃 PostgreSQL 实例；当前实现检测到 postgres 配置时以 `recovery_point_unavailable` 拒绝有迁移风险的切换（不会生成伪恢复点），需在独立可丢弃集群补验或实现受控 PostgreSQL 快照；② Windows、Linux/Docker 同卷重建、NAS 同步工具、真实浏览器刷新与切账号交互（前端仅 happy-dom/Vitest 挂载验证，无真实浏览器环境）；③ shared 模式失败回滚在初次交付时未单独执行，已在后续「C2 复审修复记录」补跑通过；④ live 切换未走真实 PyPI 下载安装（候选为真实已安装 venv 复制到最终路径）；⑤ 恢复点会复制项目文件与 SQLite 数据库，磁盘占用随数据量增长，成功/回滚完成后自动清理，维护阻断时保留供人工恢复；⑥ 真实 BM 1.1.0 业务复验仅验证引擎启动与项目 registry，未在复验内执行写入/检索（C1 预检已覆盖检索与重建，live 切换后回滚演练覆盖旧版检索）。可开放组合：SQLite × isolated/shared 的临时演练受控切换；SQLite × isolated 的临时演练失败回滚。恢复入口：管理员引擎管理页展示阶段/失败阶段/恢复状态与指引；平台重启 `InstallationService.recover()` 按持久记录恢复或进入维护阻断；内部恢复点位于部署数据根 `engine-recovery/<job-id>/`（API 不返回绝对路径）；维护阻断需暂停同步/写入、按服务器备份恢复后重启并核对运行版本。下一步：复审本轮 C2 工作树；不得将上述未验证项标为通过。 |

### C2 复审修复记录（2026-12-25，工作树基于基线 86acfb6，未提交）

| 字段 | 记录 |
| --- | --- |
| 当前进度 | 针对 C2 复审的 5 个 P1、4 个 P2 全部修复并补回归测试；保留当前工作树全部 C2 改动，未提交、未推送，等待最终复审。 |
| 实际变更 | ① P1-1：`InstallationService.recover()` 在已覆盖 `job.stage` 后改用 `job.interrupted_stage in {"switch", "business_verification"}` 与 `job.maintenance` 判断阻断，避免 `stage="switch"` 写指针后、`pointer_switched=True` 落盘前崩溃且无恢复点时误解除维护锁。② P1-2：`api/settings.py`（`PUT /embedding`、`/config`、`/settings`）、`api/agents.py`（`POST /api/workspace/agents`）、`api/auth.py`（`POST /api/register`）在 `manager.switch_maintenance_active()` 时返回 409 且不写配置/目录/数据库。③ P1-3：`engine_recovery._create_sync()` 开头用 `load_config(root)` 检查部署级 `database_url` 驱动，PostgreSQL 部署即使尚无工作区 `config.json` 也以 `RecoveryUnavailable("recovery_point_unavailable")` 拒绝有迁移风险的切换。④ P1-4：`_resolve_target()` 不再回写 `job.target`；省略 `version` 时保留 `target=None`，解析版本只写入 `candidate_version`/完成后写入 `version`，同幂等键重试仍返回原任务。⑤ P1-5：`GET /api/installation` 与 `GET /api/installation/local` 增加 `Cache-Control: no-store`，管理员权限保持不变；文档口径已区分三者不访问外网与 `/api/installation` 按需拉取 PyPI 列表。⑥ P2-6：`rolled_back` 成功分支在终态落盘前清理候选环境并清空 `candidate_environment_id`（同时把恢复点清理前移，避免轮询在看到终态时清理尚未完成）。⑦ P2-7：`_restore_storages()` 显式清理 `memory.db-journal`；`_restore_tree()` 新增 `tighten_permissions`，恢复用户 `project/` 时保留 `shutil.copy2` 原权限，仅内部配置目录与恢复点收紧权限。⑧ P2-8：`engineStatus.contextMatches()` 在 `!context` 时返回 `false`，未知部署上下文不判匹配；修正 `test_engine_switch.py` 恒真断言为 `assertFalse(point.directory.exists())`。⑨ P2-9：`tests/test_live_engine_upgrade.py` 新增 `test_shared_switch_failure_rolls_back`，补齐 shared 模式真实失败回滚演练；并在 live 回滚断言候选目录已删除、单元回滚断言候选目录、journal 清理与项目文件权限恢复。 |
| 执行证据 | 失败先行：先新增 target=None 幂等、无 config.json 的 PostgreSQL 部署拒切、`stage="switch"` 无恢复点重启阻断、维护窗口配置/Agent/注册写入 409、缓存头、候选清理与权限/journal 恢复断言；修复前对应测试失败/报错（例如 PostgreSQL 场景误成功、维护写接口返回 200、重启误为 interrupted、候选仍存在、`GET /api/installation` 缺缓存头），修复后通过。最新结果：`MEMORA_SRC=backend PYTHONUTF8=1 .venv/bin/python -m unittest tests.test_engine_switch tests.test_installations tests.test_engine_preflight tests.test_manager tests.test_architecture tests.test_updates -v`：112 通过、0 失败、0 跳过（4.632s）；`unittest tests.test_app -v`：48 通过、0 失败、1 跳过（7.193s）；真实跨版本 `tests.test_live_engine_upgrade -v`（`MEMORA_TEST_RUNTIME_ROOT=$PWD/platform-data`、`MEMORA_TEST_ENGINE_SOURCE_ROOT=/tmp/bm100-venv`）：6 通过、0 失败、0 跳过（319.197s，含 isolated/shared 预检、isolated/shared 切换成功、isolated/shared 失败回滚）；前端 `lint`、`format:check`、`test`（11 文件 66 测试）、`check`、`build` 全过；`ruff check backend tests scripts`、`ruff format --check backend tests scripts`、`git diff --check` 均退出码 0。未删测试、未关规则、未修改已发布迁移或 BM 源码。 |
| 真实集成 | 平台（工作树，基线 86acfb6 + C2 + 本次复审修复）× basic-memory==1.0.0（`/tmp/bm100-venv`）× basic-memory==1.1.0（`platform-data/basic-memory-runtime`）× SQLite × macOS。isolated 与 shared 均新增并跑通真实失败回滚演练：真实新引擎完成业务复验后注入笔记/附件/配置/平台项目映射改写再触发失败，回滚后候选环境已删除、旧版 1.0.0 恢复并重新服务。模拟边界同首次 C2 记录：候选由真实已安装 venv 复制到最终路径注入，失败与文件/配置/映射改写为故障注入，未走真实 PyPI 下载。 |
| 数据校验 | 新回归断言：`target=None` 同幂等键返回同一任务且只安装一次、task target 保持 None、version/candidate_version 为解析版本；无工作区 `config.json` 的 PostgreSQL 部署在 `backup_verification` 以 `recovery_point_unavailable` 拒绝且指针不变、候选删除；`stage="switch"` + `pointer_switched=False` + 无恢复点重启进入 `maintenance_blocked` 且维护锁保持；维护窗口内 `/api/setup/embedding`、`/api/setup/config`、`/api/setup/settings`、`/api/workspace/agents`、`/api/register` 均 409 且配置字节、项目目录条目与 user/workspace/project/agent 行数不变；`GET /api/installation` 与 `/api/installation/local` 管理端 200 且 `Cache-Control: no-store`、普通用户 403；回滚成功候选目录删除（单元与 isolated/shared live）、`memory.db-journal` 清理、用户项目文件权限 0o640 恢复；`contextMatches(record, undefined)` 为 false 且候选标注「未验证」。所有数据均为临时目录/合成内容，未读取或改动用户真实数据、NAS、正式部署配置或密钥。 |
| 风险和下一步 | 未验证项沿用首次 C2 记录并更新：PostgreSQL × isolated/shared（仍无可丢弃实例，高风险切换按设计拒绝且未实现 PostgreSQL 快照）；Windows、Linux/Docker 同卷重建、NAS 同步、真实浏览器刷新/切账号；live 切换未走真实 PyPI 下载；真实 BM 业务复验范围仍是引擎启动与项目 registry（旧版检索在回滚演练覆盖）。已补跑 shared 真实失败回滚，SQLite × isolated/shared 的临时演练切换成功与失败回滚均已实测。可开放组合：SQLite × isolated/shared 的临时演练受控切换与失败回滚。恢复入口同首次 C2 记录：管理员引擎管理页阶段/失败阶段/恢复状态与指引、`InstallationService.recover()`、内部 `engine-recovery/<job-id>/`（API 不返回绝对路径）。下一步：等待最终复审；不得将未验证项标为通过。 |
