# ADR-0005 Agent 联合检索

沿用 ADR-0004 的成员策略。GET /api/agent/v1/projects/{project_id}/search 与 MCP search_notes 保留 local 默认值和 indexed 全文模式，增加 vector 与 hybrid。POST /api/agent/v1/projects/search 与 MCP search_projects 接收 q、1 至 32 个不重复的平台 project_ids 和 mode（默认 indexed，可选 vector、hybrid）。不接受隐式全部项目。结果返回平台 project_id、path、preview、sha256。

所有 ID 在一次授权查询中校验，范围不完整返回 404。授权后按根目录核对上游外部 UUID 和内部整数编号，只向 Basic Memory 的 QUERY /v2/search/ 提交已核验编号。返回结果须同时匹配两个编号，按引擎顺序在各自根目录读取预览，同项目同路径只返回一次。单项目继续使用原单项目接口。映射未同步返回 409。引擎不可用或结果归属异常返回 503，不在平台降级或缓存。已授权的读取可完成，后续请求重新授权。

## 首轮验证

在临时数据目录运行 `python scripts/check.py`，前端 8 项、后端 57 项全部通过。Basic Memory 1.1.0 使用 SQLite 和 FastEmbed 的 BAAI/bge-small-en-v1.5。可将已下载的 FastEmbed 缓存放在 MEMORA_TEST_RUNTIME_ROOT 下的 fastembed_cache 目录中，真实集成测试会复制到临时 Workspace。英文近义查询覆盖 REST 单项目及联合检索、MCP 联合向量检索、同路径笔记及撤权。模拟 HTTP 返回仅用于测试异常归属与重复结果。临时 PostgreSQL 验证平台迁移和约束，后续验收见下文。

## 网页与 Agent 共用检索逻辑

网页使用 POST /api/workspace/projects/search，参数及结果与 Agent 联合搜索相同。用户身份由 JWT 解析，服务端只在其 Workspace 内查询活动项目。Agent 凭证无法调用用户接口。两条授权路径都在访问文件或引擎前确认整个范围。随后 application/search.py 核对项目映射并发起一次上游查询。响应禁止缓存。

网页默认使用当前项目的离线路径匹配。用户主动切换到跨项目模式并选择范围。关闭弹窗、切换账号或修改条件会取消旧请求并清除旧结果。点击命中项时按平台项目编号和相对路径跳转，明确指定的项目不可用时停止。接口保留上游首批结果，未做全量分页。

## 中文和 PostgreSQL 验收

- 在临时目录安装 Basic Memory 1.1.0，设置 MEMORA_TEST_RUNTIME_ROOT 指向包含 basic-memory-runtime 的目录。离线执行时在其 fastembed_cache 预置英文和中文模型。MEMORA_TEST_POSTGRES_URL 指向一次性平台测试库。MEMORA_TEST_VECTOR_URL 使用单独的空白 PostgreSQL 测试库，使用 postgresql+asyncpg 驱动，需提供 pg_trgm 与 vector 扩展和创建权限。该库由真实引擎建表，每轮使用新的空库，不指向用户数据。
- tests/test_chinese_search.py 在 SQLite 和 PostgreSQL 16.8 + pgvector 0.8.0 上检验向量、混合两种模式。三个项目使用相同相对路径，其中一个同内容项目不在请求范围。中文查询「宠物看病」和「西红柿怎么栽培」分别将动物医院、番茄种植笔记排在第一位。模型为 BAAI/bge-small-zh-v1.5，512 维。SQLite 默认阈值 0.55 曾漏掉第二条，验收配置为 0.35。两个样例不能推断其他语料的召回率。
- 浏览器在独立临时账号中刷新后，选择两个项目，以中文近义词搜索并打开另一个项目的同名笔记。架构页验证了撤销导演权限后联合查询拒绝，移除共享项目后恢复。
