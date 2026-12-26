# OPERATIONS.md — 部署、升级、备份与运维手册

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](architecture.md)核对。知识引擎接口化由 [ADR-0015](../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

> 面向自托管部署与日常运维。当前版本 `v0.0.3`。所有高风险操作先备份并在隔离环境演练。

## 1. 部署方式

### Docker（推荐）
```bash
git clone https://github.com/Sustainedg/Memora.git && cd Memora
docker compose up -d --build
docker compose exec platform cat /var/lib/memora/setup.code
```
- 打开 `http://localhost:8787`，输入安装码走初始化向导。
- compose 默认映射 `127.0.0.1:8787:8787`，数据卷 `platform-data` 挂到 `/var/lib/memora`。
- 已有部署升级：`docker compose build` → `docker compose run --rm platform memora db upgrade` → `docker compose up -d`。

### 本地源码运行
需要 Python 3.12+：
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
memora
```
⚠️ 必须用 `memora` 命令启动；不要用 `uvicorn memora.app:app`，只有 CLI 会启动首次初始化向导。

## 2. 初始化向导与存储布局

- 仅空数据目录、无显式密钥和数据库覆盖的部署进入向导；目录非空（除 `lost+found`）拒绝启动。
- 向导三步：管理员账号（首个账号自动管理员）→ 数据存储（SQLite 默认或 PostgreSQL，PG 账号需 `CREATEDB`）→ 嵌入模型（默认本地中文 BGE `BAAI/bge-small-zh-v1.5`，也可本地英文 BGE 或 OpenAI `text-embedding-3-small`；远程模型会收到笔记并计费）。
- 向导创建的部署固定 `shared` 模式；完成后临时服务关闭，同端口启动正式平台；管理员需再安装官方引擎。
- 数据目录布局与同步边界见 `architecture.md` 第 3 节、`data-model.md` 第 4 节。用户同步根相对路径为 `users/<User.id>/project/`；`GET /api/workspace/storage` 和设置中心只展示相对路径与目录状态（`ready` / `missing` / `conflict` / 已归档 / 待同步）。
- **不要同步** `config/`、数据库文件、`shared-engine/`、整个 `users/`；只同步各用户自己的 `project/`。切换平台前停掉旧实例与旧同步任务，避免双写；首次同步先只下载，验证后再开双向同步。
- 外部新建文件夹不会自动变成项目；归档项目保留目录但不进入有效映射。

## 3. 配置项（`MEMORA_` 前缀）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MEMORA_SECRET_KEY` | 向导生成 | JWT 签名密钥；传统部署手动指定，定下勿改；与向导凭据不能混用 |
| `MEMORA_ENGINE_MODE` | 向导 `shared`；传统部署默认 `isolated` | `isolated` / `shared` |
| `MEMORA_DATA_DIR` | `./platform-data`（容器 `/var/lib/memora`） | 数据目录，放在持久化存储 |
| `MEMORA_DATABASE_URL` | SQLite `platform.db` | 平台库与引擎库后端；PG 账号需 `CREATEDB` |
| `MEMORA_HOST` | `127.0.0.1` | 监听地址 |
| `MEMORA_PORT` | `8787` | 监听端口 |
| `MEMORA_MCP_ORIGIN` | 空 | MCP 对外 HTTPS 源地址（反代后，不带路径）；远程必须设置 |
| `MEMORA_UPDATE_REPO` | `Sustainedg/Memora` | 平台升级读取的 GitHub 发布仓库 |
| `MEMORA_UPDATE_GITHUB_API` | `https://api.github.com` | GitHub API 根 |
| `MEMORA_UPDATE_PROXY` | 空 | 升级下载代理；`HTTPS_PROXY` 仍生效 |
| `MEMORA_UPDATE_GITHUB_TOKEN` | 空 | 私有仓库/提高 API 限额 |

- 旧 `BMP_` 前缀仍兼容读取，升级无需立即改 `.env`；新部署统一用 `MEMORA_`。
- 部署配置只读；不要把密钥写入命令行、日志或提交到仓库。

## 4. 部署模式与切换

| 模式 | 引擎 | 适合 | 维护 |
| --- | --- | --- | --- |
| `isolated` | 每 Workspace 一个回环子进程与库 | 每人自定义模型，完全隔离 | 用户各自维护，管理员不能通用代理 |
| `shared` | 全平台一个回环子进程与库 | 团队共用、成本低，向导默认 | 管理员在 `/admin/engine/settings` 统一配置与维护 |

`isolated → shared` 切换：停服 + 全量备份（平台库、用户目录、引擎库/配置）→ 设置 `MEMORA_ENGINE_MODE=shared` → 启动 → 后台启动共享引擎并重新登记项目 → `/admin/engine/settings` 检查模型/索引/重排/同步 → 验收同路径隔离、索引命中、越权拒绝。回退：停服改回 `isolated`，在回退完成前不要删除共享目录和模式标记。切换前确认所有租户同意模型数据处理方式，并等维护任务结束；维护期间索引搜索可能不可用。

## 5. 引擎管理（安装、升级、切换）

- 入口：系统管理后台 → 引擎管理。安装/升级接口 `POST /api/installation/install|upgrade`（管理员、幂等键、202；资源竞争/预检/索引维护/平台升级/维护阻断占用时 409）；状态查询 `GET /api/installation/job`、`/local`、`/api/admin/engine/status`、`/api/admin/engine/compatibility`（管理员只读、禁缓存、轮询不启动引擎/不访问外网）。
- 引擎解释器唯一来源是部署指针 `engine-runtime.json`；未设置时使用兼容环境 `basic-memory-runtime`；指针非法、环境缺失或版本不一致时**拒绝启动**，不回退旧环境。
- 候选安装在 `basic-memory-environments/<UUID>/` 独立 venv；与预检共用部署级互斥（期间拒绝新引擎启动/重启/索引维护/平台升级，已运行引擎读写与本地笔记不受影响）。
- 隔离预检在临时沙箱合成两用户五项目（含中文名、空格名、Agent 前缀），跨版本时旧版真实创建临时 SQLite/PostgreSQL 库与副本并核验路径/配置/连接/端口；候选进程不得写回原目录/库或继承个人密钥。能力状态区分 `passed` / `failed` / `not_applicable` / `unverified`；任一 `failed`/`unverified` 不算已验证；记录写入 `engine-compatibility.json`（按平台版本、BM 来源/目标版本、模式、数据库、OS、功能配置区分，不含绝对路径）。
- 受控切换阶段：候选安装 → 能力验证 → 备份核验（生成可验证恢复点）→ 停旧进程 → 切换 → 业务复验 → 完成 / 自动恢复 / 维护阻断。切换前必须存在可验证恢复点（旧指针/环境、引擎配置、SQLite 数据库快照、项目目录文件、平台项目映射）；PostgreSQL 暂无本地可验证快照，有迁移风险的切换会被拒绝。
- 切换窗口内以维护状态拒绝写入（人类笔记写、代理写、Agent 写删、项目生命周期写入，以及注册/配置/嵌入/Agent 创建等返回 409）；平时不阻断已运行引擎的读写。
- 失败处理：预检失败不切换并删除候选环境；业务复验失败停止新引擎，按恢复点自动恢复旧指针/解释器/配置/数据库/文件/映射并验证旧版可用；无法完整恢复保持维护阻断并输出不含路径/密钥的恢复指引。平台重启把未完成 `running` 标中断，不自动重放；切换前中断原引擎有效，切换后中断仅按已核验恢复点安全恢复，缺失恢复点则保持维护阻断。
- 界面严格区分 PyPI 可安装列表与已验证列表；单版本或未实测组合标注「跨版本未验证」/「未验证」。

## 6. 平台自升级

- 平台以 wheel 发布，一个 wheel 含前端与后端即完整版本。管理员在 `/admin/update`：检查更新 → 下载 → SHA-256 校验 → 解压到 `releases/<版本>/` → 校验元数据与独立解释器导入 → `db upgrade` → 切换 `releases/current.json` → 原地重启。
- 任何一步失败保留原版本；服务器保留最近三个旧版本 + 当前运行版本，可回滚指针并重启。重启后未完成任务标中断，不自动重放。
- 入口接口：`GET /api/admin/update`、`/check`、`/job`，`POST /api/admin/update/install`、`/rollback`、`/restart`；未登录 401、普通用户 403、冲突 409、检查失败 502。
- 发布脚本 `scripts/release.sh`：版本号取自 `pyproject.toml`，要求工作区干净，构建前端并打 wheel，用 `gh` 创建/更新 Release，正文写 `sha256:` 行。`MEMORA_UPDATE_*` 配置私有仓库/企业 API/代理/令牌。

## 7. 备份与恢复

需要备份：

| 内容 | 位置 |
| --- | --- |
| 数据目录 | `MEMORA_DATA_DIR`（含 users、shared-engine、releases、部署与运行状态文件） |
| PostgreSQL 平台库与引擎库 | `MEMORA_DATABASE_URL` 对应的库；shared 模式的 `basic_memory_shared` 等 |
| 部署配置 | `deployment.json`（含签名密钥，权限受限；丢失需从备份恢复） |
| 模型服务密钥 | 用户/共享的 `config/basic-memory/config.json` 等配置目录 |

- 备份配置目录时注意其中可能含嵌入/重排 API key，加密保管。
- 恢复：停服 → 恢复数据目录与数据库 → 核对迁移版本 → 启动。平台不提供“重置管理员密码”，忘记密码只能将整个数据目录改名备份后重新初始化（原数据仍在备份目录）。
- 恢复点（引擎切换）在 `engine-recovery/`；切换失败自动使用；维护阻断时暂停同步和写入，按最近备份恢复服务器数据后重启并查看恢复指引。

## 8. 常见故障排查

| 现象 | 排查 |
| --- | --- |
| 8787 拒绝连接 | 服务未起或地址错误；本地 `ps aux | grep memora`，Docker `docker compose logs -f platform`；检查默认仅绑 `127.0.0.1` |
| 端口占用 | 设置 `MEMORA_PORT` 或改 compose 端口映射（容器内 8787 不动） |
| 安装码 | 数据目录 `setup.code`（容器 `/var/lib/memora/setup.code`）；初始化完成后自动删除 |
| 搜不到 | 项目登记状态 → 向量索引就绪度（不齐用「补齐向量」）→ 换过模型需重建；近期笔记可先用 local |
| 向量 0/56 或大量待生成 | 文件没变也可能缺向量；不要改 ready 标记。按 `features/04-search-and-vector-index.md` 排查 check/configure/registry/index/verify/restart 阶段 |
| 引擎安装失败 | 网络/PyPI 代理、磁盘、候选未通过预检（候选清理）、无法生成可验证恢复点（原引擎保持不变）、业务复验失败（自动恢复或维护阻断）、重启打断任务（标中断不重放） |
| MCP 401/403/421/404/409/405/406/413 | 凭证、Origin/Host、project_id 来源、写入冲突/索引映射、方法/协议、4 MiB 请求上限；见 `features/05-agents-and-credentials.md` |
| 项目目录缺失/被替换 | 暂停同步，不要新建同名空目录或删登记重建；用「同步根目录」面板的重新关联（仅清单完全一致的候选）或离线恢复原目录 |

## 9. 全新部署/迁移演练（隔离环境）

目标：全新空数据目录 + 空数据库，不复用旧卷。关键点：
1. 隔离旧部署：停旧进程与旧同步任务；新实例用全新空目录/空库。注意遗留目录回退：若新 `MEMORA_DATA_DIR` 中无 `deployment.json`/`platform.db`，而旧 `/var/lib/basic-memory-platform` 存在任一文件，平台会自动回退旧目录；拿不准先移走/隔离旧目录并核对生效目录。
2. 初始化：方式 A 向导（空目录、固定 shared）；方式 B 显式隔离配置（`MEMORA_DATA_DIR` 空目录 + `MEMORA_DATABASE_URL` + `MEMORA_SECRET_KEY` 至少 32 字节 → `memora db upgrade` → `memora`）；不混用向导凭据与覆盖项；显式配置不生成 `deployment.json`/`setup.code`。
3. 核对布局：用户根只有 `config/` 和 `project/`；每账号恰好一个默认 `project/个人知识库/`；`config/basic-memory/config.json` 指向自己的项目目录；shared 的 `main` 指向空的 `shared-engine/notes`，业务项目为 `p_<Project UUID>`。
4. 安装真实 BM 并固定版本，记录项目 ID 与目录摘要。
5. 验证持久化：同卷重启不重复初始化/不产生重复账号或项目；中断初始化需重新提交表单恢复，不自动完成；目录非空但配置缺失/无法解析时启动失败并明确报错，不要手动删库。
6. 建立同步：先只下载后双向；确认冲突行为后放开。

完整演练步骤与检查表以仓库 `README.md`「全新部署演练手册」和 `docs/storage-bm-execution-plan.md` 为准；相关测试：`tests/test_fresh_install_drill.py`、`test_fresh_storage.py`、`test_a5_acceptance.py`。
