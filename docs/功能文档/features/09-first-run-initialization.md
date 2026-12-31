# F-09 首次部署与初始化向导

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
为空数据目录的首次部署提供独立初始化向导：管理员账号、数据存储、嵌入模型选择；通过一次性安装码防止抢注；完成后同端口启动正式平台。仅 CLI 部署在满足条件时进入初始化，不提供登录/注册/知识接口。

## 角色与前置条件
- 操作者：本机/容器管理员，能访问数据目录或安装码。
- 数据目录为空（除 `lost+found`），或为带上次安装码的初始化目录。
- 未设置 `MEMORA_SECRET_KEY` / `MEMORA_DATABASE_URL` / `MEMORA_ENGINE_MODE` 覆盖项；旧部署缺失凭据时停止，不重置管理员。

## 正常流程
1. 启动 `memora`；CLI 调用 `configure` 检查数据目录。空目录生成一次性 `setup.code`（权限受限），启动临时初始化服务（仅静态资源 + `/api/bootstrap`）。
2. 打开网页输入安装码（本机回环监听且请求来自回环、使用本机 Host 时可直接设置；其他部署必须提供 `setup.code`；关闭代理地址信任，拒绝跨站提交）。
3. 填写向导选项：
   - 管理员邮箱与密码（首个用户自动管理员）；
   - 数据库：固定 SQLite 路径或分字段 PostgreSQL 凭据（账号需 `CREATEDB`）；
   - 模型：仅接受预置项（默认本地中文 BGE 等）；重排序默认关闭。
4. `POST /api/bootstrap` 返回 202 + 任务 ID；后台持久化待发布配置 → 执行版本化迁移建表 → 事务内创建管理员、Workspace 与私有 Project → 发布 `deployment.json` → 关闭临时服务，同端口启动正式平台。
5. `GET /api/bootstrap` 只返回状态、任务 ID、是否要求安装码与安全错误。
6. 管理员登录后到系统管理后台安装官方引擎并验证连接。

## 业务规则与状态转换
- 向导创建的部署固定使用 `shared` 引擎模式；传统部署默认 `isolated`。
- 首次提交即显式授权对新库执行版本化迁移；已初始化实例拒绝再次初始化。
- 成功或中断恢复均保留首个提交的账号与设置：若数据库事务已提交但配置未发布，再次提交时验证原管理员 ID 后完成发布。
- PostgreSQL 建库：先记录可恢复的临时库名与 OID，用服务器随机库名建库，记录 OID 后改正式名；重试只接续相同部署/数据库/所有者，不覆盖未知库。
- 初始化中断不可自动重放：页面显示上次中断，需重新填写并提交一次表单，由 `deployment.pending` 恢复逻辑接着完成或从空库重新开始，不重建已存在结构。
- 数据库以外的空文件夹或已创建的 PostgreSQL 引擎库不会自动删除；报告库已占用时先核实归属与备份，不覆盖。
- `deployment.json` 保存签名密钥、数据库选择、初始管理员 ID，权限受限；丢失需从备份恢复。安装码与任务状态不含管理员密码；初始化完成后 `setup.code` 删除。
- 同时提供向导凭据与部署覆盖项报错 "Do not mix wizard credentials with deployment overrides"；缺密钥但给其他覆盖项报 "Existing deployment requires MEMORA_SECRET_KEY"；`MEMORA_ENGINE_MODE` 只接受 `isolated`/`shared`。

## 权限与异常行为
- 初始化服务无认证接口，只提供静态资源与 `/api/bootstrap`；竞争提交返回 409。
- 安装码缺失/错误按向导状态拒绝；非回环部署不信任代理来源。
- 数据目录非空且无可用部署配置/缺必需密钥/配置无法解析：启动失败并明确报错；**平台永不自动清空数据库或目录**。
- 遗留目录回退：若 `MEMORA_DATA_DIR` 中无 `deployment.json`/`platform.db`，而旧 `/var/lib/basic-memory-platform` 存在任一文件，平台自动回退旧目录；拿不准先隔离旧目录并核对生效数据目录。
- 显式配置（`MEMORA_DATA_DIR` + `MEMORA_DATABASE_URL` + `MEMORA_SECRET_KEY`）不生成 `deployment.json`/`setup.code`，需先 `memora db upgrade` 再 `memora`。
- 断网环境需预先准备安装包与模型缓存。

## 可验证验收标准
- 空目录走完 SQLite 向导：账号创建、布局符合 `../architecture.md` 第 3 节、重启后不重复初始化。
- 非空目录拒绝启动；初始化中断后刷新显示状态并可恢复；重启不自动重放。
- PostgreSQL 错误凭据拒绝、重试创建平台表和共享引擎库不重复建库（OID 对比）。
- 安装码：回环免码/远程必须码、跨站拒绝、完成后删除。
- 显式隔离配置不会生成向导文件，缺密钥/非法模式报错。
- 真实浏览器与临时 PG 集群有验收记录；未验证 Docker 向导、pgvector 检索或远程模型计费请求（见 ADR-0009）。

## 相关实现与验证
- 架构/决策：`../architecture.md` 第 3、4 节、[ADR-0009](../../decisions/0009-first-run.md)、[ADR-0010](../../decisions/0010-maintenance.md)、[ADR-0013](../../decisions/0013-fresh-storage-layout.md)；运维：`../operations.md` 第 2、9 节。
- 代码：`application/initialization.py`、`api/bootstrap.py`、`infrastructure/deployment.py`、`infrastructure/db/initialization.py`、`cli.py`。
- 测试：`tests/test_initialization.py`、`tests/test_fresh_storage.py`、`tests/test_fresh_install_drill.py`、`tests/test_a5_acceptance.py`、`frontend/tests/initialization.test.ts`。
