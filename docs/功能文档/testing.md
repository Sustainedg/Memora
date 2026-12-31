# TESTING.md — 测试策略、执行命令与验收门槛

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](architecture.md)核对。知识引擎接口化由 [ADR-0015](../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 1. 原则

- 现有测试使用 `unittest`；新增沿用 `unittest.TestCase`、`unittest.IsolatedAsyncioTestCase` 与 FastAPI `TestClient`。迁移 pytest 需单独评估。
- 单元测试不访问生产数据或真实服务；涉及文件/数据库/引擎的测试使用临时目录与临时库，不操作本机用户数据。
- 模拟测试必须说明模拟边界；仅检查 OpenAPI、HTTP 200 或 TypeScript 构建，不能作为项目内容隔离的验收证据。
- 外部运行时（Basic Memory）默认 mock；真实安装测试显式 opt-in。
- **记录实际执行结果**：报告通过、跳过、失败、未验证项；没执行的命令不能标记通过；不能用 mock 代替真实集成验收。

## 2. 一键检查

在仓库根目录执行（检查脚本遇错即停）：

```bash
python scripts/check.py --install   # 首次或依赖变化后：安装前端依赖与 Python 包
python scripts/check.py             # 日常：前端 lint → format → test → build → 后端 ruff → unittest
```

`scripts/check.py` 顺序：

1. `frontend/`：`pnpm lint`（ESLint，含显式 any、直接 fetch、`v-html`、`innerHTML` 等检查）、`pnpm format:check`（Prettier）、`pnpm test`（Vitest）、`pnpm build`（`vue-tsc --noEmit && vite build`）。
2. 后端：`ruff check backend compat tests scripts`、`ruff format --check ...`、`unittest discover -s tests`。
3. GitHub Actions `Quality / quality-gate` 在 push、pull_request、workflow_dispatch 上运行同一入口（Python 3.13、Node 24、pnpm 11.25.0）。要真正阻止未通过检查的合并，目标分支规则需要求 PR 合并且 `quality-gate` 成功，并限制绕过权限。

单独运行示例：

```bash
python -m unittest discover -s tests -v
python -m unittest tests.test_app -v
cd frontend && pnpm test
```

## 3. 测试分层与重点

| 层 | 代表文件/范围 | 必须覆盖 |
| --- | --- | --- |
| 架构约束 | `tests/test_architecture.py` | 领域层/应用层跨层导入、路径拼接、部署配置导出密钥、配置只读 |
| 认证与隔离 | `tests/test_app.py`、`tests/test_workspace.py` | 用户 A 不能读用户 B 的 Workspace/Project/笔记/图谱/摘要/搜索/代理；管理员不能读正文 |
| Agent 与 MCP | `tests/test_app.py`（PrivateAgentTests、StreamableMCPTests）、`tests/test_scoped_search.py` | 同 Workspace 双 Agent、同路径笔记、跨 Workspace、禁用、轮换、授权前拒绝、MCP 真实 SDK |
| 共享项目 | 授权矩阵、撤权、在途请求、写冲突、归档恢复 | 无 write 不能创建/编辑/移动；无 delete 不能删除；撤权即时生效 |
| 项目生命周期与存储 | `tests/test_project_relocation.py`、`test_storage_layout.py`、`test_concurrency.py`、`test_config_publication.py` | 名称规则、目录身份、改名/迁移/重新关联、blocked 隔离、清单校验、路径逃逸、符号链接、并发写 |
| 迁移与约束 | `tests/test_migrations.py` | 空库、旧库升级、默认项目登记为 user_private；SQLite 与可选 PostgreSQL 约束 |
| 首次初始化与演练 | `tests/test_initialization.py`、`test_fresh_storage.py`、`test_fresh_install_drill.py`、`test_a5_acceptance.py` | 向导状态、deployment.json、中断恢复、两路径初始化演练、目录布局 |
| 引擎生命周期 | `tests/test_installations.py`、`test_engine_preflight.py`、`test_engine_switch.py`、`test_index_jobs.py`、`test_manager.py` | 任务互斥/幂等、指针非法拒绝、候选安装清理、预检能力状态、恢复点/回滚/维护阻断、索引失败恢复 |
| 平台升级 | `tests/test_updates.py`、`test_frontend.py` | 版本解析、摘要校验、解压防护、指针切换、回滚、任务互斥、管理员路由、静态资源缓存 |
| 搜索与向量 | `tests/test_scoped_search.py`、`test_graph.py`、`test_live_runtime.py`、`test_vector_engine.py`、`test_chinese_search.py` | 授权范围、双编号匹配、去重、关联映射异常拒绝、真实 BM 索引、中英文模型、维度切换 |
| 前端 | `frontend/tests/*.test.ts`（workspace、agents、membership、search、storage、installation、engine、vectorJob、updates 等） | 加载/空/失败、防重复提交、刷新恢复、断网、账号切换、迟到响应、路由与权限展示 |

## 4. 真实集成测试（显式 opt-in）

设置以下环境变量到**一次性临时目录/数据库**，不得指向用户数据或生产库：

| 变量 | 用途 |
| --- | --- |
| `MEMORA_TEST_POSTGRES_URL` | 一次性 PostgreSQL 的 SQLAlchemy asyncpg 地址，验证平台迁移与约束（独立事务/临时 schema） |
| `MEMORA_TEST_SETUP_POSTGRES_URL` | 可丢弃集群内空平台库，`test_initialization.py` 会执行建库操作，仅限独立测试集群 |
| `MEMORA_TEST_VECTOR_URL` | 单独空白 PostgreSQL 测试库（需 pg_trgm、vector 扩展与创建权限），由真实引擎建表 |
| `MEMORA_TEST_RUNTIME_ROOT` | 含 `basic-memory-runtime` 虚拟环境的临时目录；可预置 `fastembed_cache`；用于真实多项目映射、Agent 索引、中文搜索等 |
| `MEMORA_VECTOR_RUNTIME_ROOT` | 隔离 BM 安装根目录，启用 `tests/test_vector_engine.py`（384↔1024 维切换、增量补齐、错误维度拒绝） |
| 其他 `MEMORA_TEST_*` | 见各测试文件顶部说明（如共享向量、引擎来源） |

真实场景覆盖示意（以仓库记录为准）：
- Basic Memory 1.1.0 + SQLite：双项目映射、同路径双 Agent 隔离、共享项目索引与撤权、重新关联、blocked 隔离。
- 中文近义搜索 `tests/test_chinese_search.py`：SQLite 与 PostgreSQL 16.8 + pgvector 0.8.0；模型 `BAAI/bge-small-zh-v1.5` 512 维；样例验证“宠物看病”“西红柿怎么栽培”排序，默认阈值 0.55 曾漏召回，验收配置 0.35；两个样例不代表其他语料召回率。
- 受控引擎切换与失败回滚：Basic Memory 1.0.0 → 1.1.0，SQLite × macOS 下 isolated/shared；故障注入业务复验失败与文件/配置/映射改写。
- 平台升级：覆盖版本解析、SHA-256、解压防护、指针/回滚/任务互斥；未在自动化中验证真实 GitHub Release 下载、容器 PID 1 替换与跨版本数据库迁移。

## 5. 验收门槛与已知限制

- PR/交付门槛：`python scripts/check.py` 通过（或明确列出哪些因环境跳过）；行为变更对应的新增/调整测试通过；无 P0/P1 或明确违反验收标准的缺陷。
- 真实集成测试不能把“跳过”当通过；报告需单列跳过原因。例如符号链接权限不足的 Windows 环境曾出现 `WinError 1314`，未执行拒绝访问断言，需在具备权限的 Windows/Linux 环境补验。
- 未验证或待补验常见项：真实远程模型/计费、生产 PostgreSQL 向量维度迁移、多实例并发、真实浏览器交互（部分 ADR 记录做过浏览器验证但未自动化）、真实 NAS 同步工具冲突、Linux/Docker 下部分组合、真实断电/跨版本升级。
- 禁止以“重启成功/HTTP 200/构建通过”替代语义检索就绪、隔离有效或迁移可回滚的证据。
