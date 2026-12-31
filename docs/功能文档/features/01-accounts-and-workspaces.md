# F-01 账号、登录与工作区隔离

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
为人类用户提供注册、登录、个人资料和会话能力；每个账号对应唯一 Workspace（当前一用户一 Workspace），按 Workspace 隔离全部项目、笔记、搜索、图谱和历史。首个注册账号自动成为管理员。

## 用户角色与前置条件
- 访客：可注册、登录。
- 普通用户：管理自己 Workspace 内的 Project 与笔记、Agent、共享授权、设置。
- 管理员：在普通用户身份之外，额外可访问系统管理后台（引擎管理、平台升级、全局聚合统计）；**不因此获得读取他人笔记正文的权限**。

## 正常流程
1. `POST /api/register`：邮箱（统一转小写）+ 密码（至少 9 字符）；在注册锁与数据库事务内判断首账号 → 创建 User、Workspace 和初始 `user_private` 项目 `个人知识库` → 返回 JWT。
2. `POST /api/login`：校验邮箱与密码哈希 → 返回 JWT（HS256，12 小时有效）。
3. `GET /api/me`：返回当前账号信息与是否共享引擎（`shared_engine`）。
4. `GET/PUT /api/me/profile`：读取/保存昵称（≤64）、简介（≤280）、头像（96×96 RGBA Base64 固定 49152 字符）；首次保存 version 0→1。
5. 退出登录由前端清除本地令牌与页面状态；无服务端会话表。

## 业务规则与状态转换
- 首账号判定与用户创建在同一事务/注册锁内完成，避免并发注册产生多个管理员。
- 邮箱唯一；密码使用 `pwdlib` 推荐算法（Argon2）单向哈希；平台无法还原明文，因此没有找回密码入口，只能重新初始化平台（见 `09-first-run-initialization.md`）。
- 每个 User 通过唯一 `owner_id` 拥有一个 Workspace；`Workspace.sync_pending` 初始为 true。
- isolated 模式下注册时还按 Workspace 创建引擎数据库；shared 模式下所有 Workspace 共用引擎库。数据库/目录创建失败时注册处理按既有恢复路径处理。
- 资料更新按 `(user_id, version)` 乐观并发；当前 version 不匹配返回 409；邮箱、角色、密码不可经资料接口修改。
- 头像只接受固定长度像素编码或清空空串，不接受外部 URL 或原始文件。

## 权限与异常行为
- 缺失/无效 JWT 返回 401 并带 `WWW-Authenticate: Bearer`；管理员接口未登录 401、非管理员 403。
- 账号不存在/邮箱已注册：按接口契约返回 401/409 等错误，不泄露敏感信息。
- 跨用户访问项目 ID、笔记路径、搜索、图谱、摘要、代理时，服务端按认证用户的 Workspace 校验并拒绝（用户侧不存在/无权按契约返回 404 或 403）。
- 管理员聚合接口只返回统计值（用户数、工作区数、项目数、笔记数、存储占用、向量就绪），不返回正文；读取失败返回 503 或未知统计，不伪造零值。
- 密码、JWT、Authorization 头不进入日志或错误消息。

## 可验证验收标准
- 首个注册账号 `is_admin=true`，第二个为普通用户；普通用户访问 `/admin` 接口返回 403，未登录返回 401。
- 用户 A 不能列出、读取、搜索、图谱查询用户 B 的 Workspace/Project；猜中 ID 或路径同样被拒。
- 管理员访问另一用户项目正文被拒；管理员概览仅有聚合值。
- 资料并发保存：旧版本请求返回 409，不覆盖新值。
- 头像超限、外部地址或非法编码被拒。
- 登录凭证过期/篡改后请求返回 401。

## 相关实现与验证
- 架构与授权：`../architecture.md`、`../security.md`、[ADR-0001](../../decisions/0001-project-authorization-boundary.md)、[ADR-0006](../../decisions/0006-frontend-spaces.md)。
- 代码：`backend/memora/auth.py`、`application/accounts.py`、`api/auth.py`、`infrastructure/db/models.py`（User/Workspace/AccountProfile）、迁移 `0001`–`0003`、`0007_profile`。
- 测试：`tests/test_app.py`、`tests/test_migrations.py`、`tests/test_workspace.py`。
