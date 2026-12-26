# 编码规范

> 适用于 Python/FastAPI 后端、Vue/TypeScript 前端和后续多用户、多 Agent 功能。第 8 节列出自动检查范围，其余要求按下表提交评审证据。

## 按阶段执行的合并检查

以下是新增和改动代码的验收要求。当前实现与目标的差距见[第一阶段核查](phase-one-review.md)。后文的 Agent、共享、向量等测试随相应能力交付，未实现的功能要明确标为未覆盖。

| 变更 | 评审时必须能回答的问题 | 最小验证 |
| --- | --- | --- |
| 第一阶段项目读取 | 谁确定 Workspace？显式 ID 缺失、无效、已归档分别如何处理？读取是否触发其他项目的同步？ | 两用户、同用户两项目同路径、切换默认后再查显式 ID、运行时离线、配置同步失败 |
| 生命周期或数据库 | 哪个事务确保持久状态？文件操作和上游调用失败后谁重试？ | 重试不重复建项目，旧数据升级后仍能读，归档与恢复保留原 ID 和文件 |
| 引擎安装、升级等长任务 | 谁拥有任务？刷新后从哪里恢复？同一资源如何互斥？ | 提交后立即查询、并发提交、切页刷新、断网恢复、后台失败和平台重启。安装时另一个用户仍能读写笔记 |
| 第二阶段 Agent | 主体来自哪个凭证？授权在哪次查询生效？拒绝时有无存储或上游调用？ | 同 Workspace 双 Agent、跨 Workspace、用户私有项目、禁用、凭证轮换、默认项目变化、重复创建 |
| 第三阶段共享 | 谁能读、写、删？撤销从何时生效？ | 授权矩阵、撤销后新请求、缓存失效、并发写冲突、在途请求 |

- 新增项目入口先区分人类管理操作与内容操作。只有既有人类兼容接口可使用默认项目。显式 ID 无效时终止请求。
- 内容用例接收服务端解析的主体、平台项目 ID 和动作。授权后才向存储传递已核验的根路径或上游映射。普通查询不得负责修复整个 Workspace。
- 模拟测试说明模拟边界。仅检查 OpenAPI、HTTP 200 或 TypeScript 构建，不能作为项目内容隔离的验收证据。
- 优先按用例提取重复逻辑。现有 ORM 模型可留在基础设施层，无需为满足目录规范复制一套同字段对象。

## 1. 通用规则

- 先定义领域对象、授权矩阵和 API/数据契约，再实现功能。架构决策记入 docs/功能文档/architecture.md；改变边界或兼容行为的决定增加 ADR。
- 改动进入对应业务模块，避免继续把路由、授权、SQL、文件操作集中塞入 app.py 或 main.ts。
- 所有用户输入均不可信；路径、配置、查询和 Agent capability 必须服务端校验。
- 权限必须后端执行。前端隐藏按钮不是安全控制。
- 错误不能泄露密码、token、API key、其他用户笔记路径或受限对象是否存在。
- 新依赖说明用途与维护状态，随改动更新锁文件。

## 2. 目录与依赖方向

逐步演进，不要求一次性重写：

- backend/memora/api/：FastAPI 路由、请求/响应模型和依赖注入，不直接写 SQL 或笔记文件。
- backend/memora/application/：注册、工作区、Project、Agent、笔记等用例，编排事务和领域服务。
- backend/memora/domain/：User、Workspace、Project、Agent、ProjectAgentGrant、ActorContext、授权策略和领域错误；不依赖 FastAPI、SQLAlchemy 或文件系统。
- backend/memora/infrastructure/db/：SQLAlchemy、Session、Repository 和迁移。
- backend/memora/infrastructure/notes/：Markdown 存储、路径校验和索引适配。
- backend/memora/infrastructure/runtime/：安装包元数据、发布列表和安装子进程。现有进程调度在 manager.py，后台任务生命周期在 application/installations.py。
- backend/memora/app.py：应用组装、路由注册和生命周期。
- frontend/src/api/：类型化 HTTP 客户端与 API schema。
- frontend/src/ 下按页面和功能拆分 Vue 组件。state.ts 管理工作区，installation.ts 管理安装任务，markdown.ts 管理安全渲染。仅在功能确有多个子模块时再分目录。
- compat/basic_memory_platform/：改名兼容层，只转出 `memora` 的版本和命令行入口，不写业务代码；下一轮大版本移除（[ADR-0012](../decisions/0012-memora-rename.md)）。

依赖方向为 api → application → domain。infrastructure 实现应用层/领域层定义的端口；领域层不得反向依赖框架、数据库或运行时 SDK。

## 3. Python 后端

- 使用 Python 3.12+。公开函数、模型字段和外部边界数据结构写类型。避免扩散 Any；第三方动态响应应在入口校验。
- 按 PEP 8 命名：模块/函数/变量 snake_case，类 PascalCase，常量大写。异步 I/O 用 async/await；阻塞文件扫描、进程等待和网络调用不能占用事件循环。
- FastAPI 路由保持薄：校验 schema、解析 ActorContext、调用用例、转换 HTTP 响应；授权逻辑集中在策略/服务。
- Pydantic 明确长度、范围、枚举和可空性。禁止把未验证 dict 直接合并进运行时配置。
- SQLAlchemy 查询使用显式 where 和参数绑定。租户资源始终按 workspace_id 过滤，从已授权根对象开始关联查询。
- schema 变化使用版本化 migration；生产请求和启动过程不得隐式改 schema。
- 文件访问统一经过适配器：根目录包含检查、拒绝路径穿越和符号链接逃逸、原子写入、冲突检测。
- 外部进程以参数数组启动，不拼 shell 命令；明确超时、退出码、输出长度和清理。输出不得含密钥。
- 领域层抛领域错误，API 层映射 HTTP 状态；不允许吞掉异常后返回成功。
- Session、事务和子进程生命周期局部清楚；避免把 AsyncSession、Request 或运行时状态放入全局可变业务对象。

### 后台任务与外部程序

1. 长任务由应用生命周期持有。提交成功返回 202 和任务 ID，完成状态通过独立、禁止缓存的接口查询。浏览器断开不取消任务。竞争同一安装环境时只允许一个写入者，后续请求返回 409。
2. 明确任务范围与恢复语义。全平台安装任务只允许管理员提交。工作区任务必须按所属 Workspace 查询。任务开始前持久化，结束时记录结果。重启后无法确认连续执行的任务标记中断，不能静默重跑有副作用的步骤。
3. 任务执行与状态读取分离。轮询不触发安装、引擎启动或外网请求。引擎不可用时普通本地请求不等待安装锁。引擎已安装、工作区进程运行、项目同步与索引就绪分别判断。
4. 优先读取结构化元数据。禁止依赖本地化命令行输出解析版本。连续消费子进程输出，限制单行和历史长度，按白名单生成事件。未提供可靠总量时只显示阶段和耗时。计数必须标明分母含义。
5. 每个外部步骤有超时、取消和进程回收路径。仅在后台任务最外层兜底捕获异常并标记失败。对外仅提供可操作错误码，不回传原始命令、环境、安装日志或路径。

## 4. TypeScript 前端

- 遵循严格 TypeScript，不新增 any；定义 API 响应类型并经统一客户端解析。当前 tsconfig 已启用 strict、noUnusedLocals、noUnusedParameters。
- 变量/函数用 camelCase，类型/组件用 PascalCase。服务端 JSON 保持 snake_case，必要映射只在 API 边界做一次。
- 不把用户内容直接拼成 HTML。Markdown 先解析再用 DOMPurify 清洗；自定义链接通过 DOM API 构造。
- fetch、认证头和错误转换集中在 API 客户端，页面不重复实现。
- 页面不决定 Agent 权限；权限由服务器响应，且每个后端请求仍需重新授权。
- 异步操作需有加载、成功、失败和防重复提交状态；切换账号时清除旧请求结果和页面状态。
- main.ts 负责挂载 Vue 应用。navigation.ts 注册路由，router.ts 处理身份与离开守卫。admin/、workspace/ 分别维护两套布局，路由按需加载。页面按功能模块维护，跨页面的项目、账户和请求状态在 state.ts 管理。新增设置同步更新后端类型、范围、前端分组及说明。页面卸载后不得提交失效响应。
- 认证完成后先展示应用框架。摘要、图谱、引擎、本地版本和外部版本列表各自处理加载与失败。下拉框明确绑定 value，默认选项必须来自实际列表，加载和空列表都显示占位并禁用提交。
- 任务进度以服务端为准。刷新、切页、切换账号、轮询失败后重连均须验证。轮询要有超时、重试间隔和过期响应保护，退出登录后停止并清空。不得将网络错误当成任务失败或成功。

## 5. API、命名与数据

- REST 路径表达资源，HTTP 方法表达动作。可兼容保留现有 /api/workspace/notes；Project 路由必须从 ActorContext.workspace_id 下加载 Project 并授权当前动作；Agent 接口必须验证 Agent 与 Workspace 的服务端关系。
- JSON 字段用 snake_case；标识符使用 UUID。客户端对象 ID 仍要校验 Workspace 所属。
- 区分认证与授权：无有效登录返回 401；已认证无权执行返回 403；敏感对象可统一返回 404 防止枚举。
- 写入提供并发控制；可重试的创建/外部副作用应有幂等键或重复请求保护。
- 时间以带时区 UTC 存储，API 使用 ISO 8601。
- 固定术语 User、Workspace、Project、Agent、ProjectAgentGrant、ActorContext、workspace_id、project_id、agent_id、visibility、permission；避免未定义含义的 owner、tenant、private 等泛称。Project 是首要授权边界，Note 默认继承 Project 权限。

## 6. 安全与隐私

- ActorContext 由已验证凭证和数据库关系构造，不接受 body/header 自报的用户、Workspace 或 Agent ID。
- 所有读取入口复用相同策略：read、list、search、graph、preview、vector、export、attachment、proxy。
- Agent token 与人类 JWT 分开；不得把浏览器 token、MEMORA_SECRET_KEY、数据库连接串或 provider API key 传给模型工具。Agent 不得调用未过滤的 /api/memory 代理或直连 Basic Memory 运行时。
- 密钥只在写入边界接收；存储使用权限受限/加密方案；读取接口只返回 configured 状态。
- 日志仅记录主体 ID、对象 ID、动作、结果、耗时和追踪 ID。禁止记录正文、密码、Authorization 头、JWT、API key 和完整数据库连接串。
- 跨用户/Agent 验证需分别覆盖详情、列表、搜索、图谱、缓存和代理路由。

## 7. 测试与质量门槛

现有测试使用 unittest。新增测试沿用 unittest.TestCase、IsolatedAsyncioTestCase 和 FastAPI TestClient；迁移 pytest 需单独评估依赖与 CI。

- 单元测试覆盖授权策略、路径规范化；不访问生产数据或真实服务。
- API 至少验证：用户 A 不能读用户 B 的 Workspace 或 Project；Agent A 不能读 Agent B 的私有 Project；同 Workspace Agent 可读共享 Project；无 can_write 时不能创建、编辑或移动；只有同时有 can_write 和 can_delete 才能删除共享笔记。
- 搜索、图谱、向量、预览、导出分别验证隔离，不能只测单篇 GET。
- 文件测试覆盖绝对路径、..、符号链接、重复创建、并发更新和临时文件清理。
- 迁移测试覆盖空库、旧库和旧笔记默认登记为 user_private Project，不自动开放给 Agent。
- 外部运行时使用 mock；真实 Basic Memory 安装测试保持显式 opt-in。
- 安装流程覆盖中文目录、无网络、缺少元数据、非 UTF-8 输出、撤回版本、重复提交和失败后重试。涉及前后端契约变更时检查运行中的 API 路由与构建产物是否同版，验证一次真实浏览器刷新。
- 前端保留 pnpm check、pnpm build；新增页面覆盖关键 API 错误与登录切换。
- PR 记录实际执行的检查；没执行的命令不能标记通过。

## 8. 当前工具与提交流程

- Python 版本和依赖以 pyproject.toml 为准；前端依赖由 pnpm-lock.yaml 锁定。
- 在仓库根目录激活独立虚拟环境。CI 使用 Python 3.13、Node.js 24 和 pnpm 11.25.0。首次或依赖变化后运行 `python scripts/check.py --install`，日常运行 `python scripts/check.py`。脚本遇错即停。前端产物参与 Python 打包，因此先构建前端。
- 前端执行 ESLint、Prettier、Vitest、vue-tsc 和 Vite 构建。检查显式 any、直接调用 fetch、v-html、innerHTML 及部分 Vue 模板错误。组件内外的数据流和渲染安全仍需评审。
- 后端执行 Ruff lint、格式检查和 unittest。B008 仅对指定 FastAPI 工厂调用豁免。tests/test_architecture.py 检查领域层直接导入平台其他层、常见框架和文件系统模块，以及应用层直接导入 FastAPI、api 或 app。动态导入、间接依赖及既有跨层耦合仍需评审。
- GitHub Actions 工作流在 push 和 pull_request 上运行同一入口。要阻止未通过检查的合并，目标分支规则需要求通过 PR 合并及 `quality-gate` 成功，并限制绕过权限。仅添加工作流不会更改远端分支规则。
- 评审者按阶段验收表核实隔离、迁移、真实引擎和浏览器验证。跳过的测试单列。变更检查配置或增加豁免时，说明范围和理由，并用违规样例确认其余约束仍然生效。
- 沿用仓库已有 Conventional Commits 风格，例如 feat(scope):、fix(scope):、docs(scope):、refactor(scope):。
- API、配置、权限、部署或存储结构改变时同步更新 README、架构文档和 ADR。
- PR 描述包含背景、行为变化、授权影响、数据迁移、验证命令和未验证项。不要提交 .env、平台数据、虚拟环境、构建产物或用户笔记。

部署配置只读。CLI、settings.py 和 infrastructure/deployment.py 禁止直接回写 os.environ 或调用 os.putenv 注入凭据。tests/test_architecture.py 对直接赋值和常见修改调用提供检查与反例，别名和间接操作仍需评审。

## 9. 功能规格与实施方案维护

- 按完整业务能力明确预期行为、权限、异常、验收标准；见 [功能规格索引](features/README.md)。未实现的内容标明拟议，验收通过后再写入当前行为。
- 普通功能：明确规格 → 简短技术方案 → 实施与测试 → 独立复审 → 同步受影响文档；纯样式/小修复可裁剪。认证授权、数据迁移、备份恢复、架构重构等高风险变更需评估回滚、真实环境验收与未验证项。
- 实施方案用 Git 保留一份权威记录，完成后标记状态并关联提交、验证和后续决策，不制造多份竞争“最终版”。见 [实施方案索引](../任务计划/README.md)。
- 重大架构/业务决策保留原因及替代关系；当前可执行约束在仓库维护。日常更新只涉及实际变更，不机械重写全部文档。
