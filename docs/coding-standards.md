# 编码规范

> 适用范围：当前 Python/FastAPI 后端、TypeScript/Vite 前端和后续多用户、多 Agent 功能。本文建立约定；不表示所有检查工具已接入 CI。

## 1. 通用规则

- 先定义领域对象、授权矩阵和 API/数据契约，再实现功能。架构决策记入 docs/architecture.md；改变边界或兼容行为的决定增加 ADR。
- 改动进入对应业务模块，避免继续把路由、授权、SQL、文件操作集中塞入 app.py 或 main.ts。
- 所有用户输入均不可信；路径、配置、查询和 Agent capability 必须服务端校验。
- 权限必须后端执行。前端隐藏按钮不是安全控制。
- 错误不能泄露密码、token、API key、其他用户笔记路径或受限对象是否存在。
- 新依赖说明用途与维护状态，随改动更新锁文件。

## 2. 目录与依赖方向

逐步演进，不要求一次性重写：

- backend/basic_memory_platform/api/：FastAPI 路由、请求/响应模型和依赖注入，不直接写 SQL 或笔记文件。
- backend/basic_memory_platform/application/：注册、工作区、Project、Agent、笔记等用例，编排事务和领域服务。
- backend/basic_memory_platform/domain/：User、Workspace、Project、Agent、ProjectAgentGrant、ActorContext、授权策略和领域错误；不依赖 FastAPI、SQLAlchemy 或文件系统。
- backend/basic_memory_platform/infrastructure/db/：SQLAlchemy、Session、Repository 和迁移。
- backend/basic_memory_platform/infrastructure/notes/：Markdown 存储、路径校验和索引适配。
- backend/basic_memory_platform/infrastructure/runtime/：上游 Basic Memory 安装、进程和 API 适配。
- backend/basic_memory_platform/app.py：应用组装、路由注册和生命周期。
- frontend/src/api/：类型化 HTTP 客户端与 API schema。
- frontend/src/features/：登录、笔记、图谱、设置、管理等功能。
- frontend/src/shared/：共享 UI、安全渲染与格式化。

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

## 4. TypeScript 前端

- 遵循严格 TypeScript，不新增 any；定义 API 响应类型并经统一客户端解析。当前 tsconfig 已启用 strict、noUnusedLocals、noUnusedParameters。
- 变量/函数用 camelCase，类型/组件用 PascalCase。服务端 JSON 保持 snake_case，必要映射只在 API 边界做一次。
- 不把用户内容直接拼成 HTML。Markdown 先解析再用 DOMPurify 清洗；自定义链接通过 DOM API 构造。
- fetch、认证头和错误转换集中在 API 客户端，页面不重复实现。
- 页面不决定 Agent 权限；权限由服务器响应，且每个后端请求仍需重新授权。
- 异步操作需有加载、成功、失败和防重复提交状态；切换账号时清除旧请求结果和页面状态。
- 逐步拆分 main.ts；引入大型 UI 框架前先评估迁移成本与收益。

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
- Agent token 与人类 JWT 分开；不得把浏览器 token、BMP_SECRET_KEY、数据库连接串或 provider API key 传给模型工具。Agent 不得调用未过滤的 /api/memory 代理或直连 Basic Memory 运行时。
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
- 前端保留 pnpm check、pnpm build；新增页面覆盖关键 API 错误与登录切换。
- PR 记录实际执行的检查；没执行的命令不能标记通过。

## 8. 当前工具与提交流程

- Python 版本和依赖以 pyproject.toml 为准；前端依赖由 pnpm-lock.yaml 锁定。
- 目前 Ruff 配置只忽略 FastAPI 常见的 B008。建议先在 CI 配置 Ruff lint/format，再将它们作为强制门槛。
- 前端已有 pnpm check、pnpm build；尚无 lint/test 脚本。
- 沿用仓库已有 Conventional Commits 风格，例如 feat(scope):、fix(scope):、docs(scope):、refactor(scope):。
- API、配置、权限、部署或存储结构改变时同步更新 README、架构文档和 ADR。
- PR 描述包含背景、行为变化、授权影响、数据迁移、验证命令和未验证项。不要提交 .env、平台数据、虚拟环境、构建产物或用户笔记。
