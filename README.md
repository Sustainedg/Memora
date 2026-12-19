<h1 align="center">🧠 Basic Memory Platform</h1>

<p align="center">独立自托管的 Web 控制台 —— 用于安装、配置与管理上游 Basic Memory 包。</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-blue" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-blue" alt="FastAPI 0.115+">
  <img src="https://img.shields.io/badge/version-0.0.1-blue" alt="版本 0.0.1">
</p>

> **设计边界**  
> 本项目不内嵌、不导入 Basic Memory 源码。Basic Memory 由平台按需安装到受管理的虚拟环境中。

---

## 🗎 项目结构

根目录按前后端划分，结构一目了然：

```text
.
├─ backend/            # 后端服务（Python / FastAPI）
│  └─ basic_memory_platform/
├─ frontend/           # 前端界面（Vue 3 / TypeScript / Vite）
├─ tests/              # 自动化测试
├─ Dockerfile
├─ compose.yaml
└─ pyproject.toml
```

---

## 文档入口

- [前端架构图](docs/frontend-architecture.html) 可离线打开，查看双入口、模块职责、请求路径和权限演示。
- [后端架构图](docs/backend-architecture.html) 可在本地浏览器打开，按打开笔记、同步项目和安装引擎三个场景查看请求路径。

- [第一阶段核查](docs/phase-one-review.md)记录已验证的行为、故障复现和接入 Agent 前的验收条件。
- [架构规划](docs/architecture.md)：现状、目标边界、Workspace、Project 与 Agent 项目级授权模型及分阶段实施顺序。
- [编码规范](docs/coding-standards.md)：后端、前端、授权、存储、测试和提交约定。
  - 在仓库根目录使用独立 Python 虚拟环境、Node.js 24 和 pnpm 11.25.0。首次执行 `python scripts/check.py --install` 安装依赖并检查，日常执行 `python scripts/check.py`。检查会重新构建前端。
- [ADR-0001：Project 授权边界](docs/decisions/0001-project-authorization-boundary.md)：采用 Project 作为首要记忆访问控制边界的决定。
- [ADR-0011：平台后台原地升级](docs/decisions/0011-platform-self-upgrade.md)：在系统管理后台完成平台自身的检查、升级、回滚与原地重启。

## ✦ 功能速览

- **多工作区与多项目**：每个账号拥有独立 Workspace，可创建多个 Project；旧 `notes/` 目录会作为默认私有 Project 保留。
- **项目级访问路由**：笔记、图谱、摘要和 Basic Memory API 请求都绑定平台 Project ID，并由服务端映射到对应的 Basic Memory Project。
- **归档与恢复**：归档后立即停止平台访问，保留 Markdown 和笔记历史。项目注册通过工作区同步更新。归档项目保留名称，恢复需要原目录仍存在。
- **账号与权限**：全新平台上的首个账号获取管理员角色，之后注册的账号仅拥有工作区访问权。
  - 受保护接口缺少有效登录凭证时返回 401。普通账号访问管理员功能时返回 403，保留登录状态。
- **管理员概览**：聚合展示注册用户数、工作区数、笔记数、存储占用、向量就绪度与 Basic Memory 版本；仅提供聚合计数，工作区笔记内容仅对其所有者可见。
- **个人知识空间**（`/app`）直接打开笔记工作台。左栏切换项目和浏览文件夹，中间编辑 Markdown，右栏展示局部图谱、反向链接和出站链接。输入 `[[` 可补全当前项目的笔记路径。
- **设置中心**（`/app/settings`）可从左下角的齿轮或头像打开。个人资料支持昵称、简介、上传或移除头像。登录邮箱只读。空间统计、项目管理、Agent、凭据、工作区设置和同步均在此处。
- **升级** 请先备份平台数据库，再运行 `basic-memory-platform db upgrade` 到 `0007_profile`。这次迁移新增个人资料表，旧账号在首次保存前使用默认资料，原笔记和权限保持不变。
- **系统管理后台**（`/admin`）由管理员直接访问独立地址，用户网站不提供跳转。平台概览与引擎管理独立加载。反向代理需将 `/login`、`/app`、`/admin` 和后两者的子路径转发到平台服务，以支持刷新和直接访问。
- **平台升级**（`/admin/update`）仅管理员可用：在系统管理后台检查更新、升级、回滚或原地重启，升级包经 SHA256 校验后落到数据目录，失败时保留原版本。详见「[平台升级](#️-平台升级)」与 [ADR-0011](docs/decisions/0011-platform-self-upgrade.md)。
- **独立模式的工作区设置**支持检索、嵌入、重排序、索引、笔记和环境参数。可搜索参数名、测试嵌入连接和批量保存。平台建议值只作参考，未写入的参数由实际安装的引擎决定。
- **笔记版本**保留平台编辑器最近 30 次修改前的快照。旧版本先载入编辑器，确认保存才会覆盖当前正文。直接修改文件或调用上游 API 不产生平台快照。备份时包含工作区内的 `history/`。
- **后台 → 引擎管理**提供版本检测、管理员安装与切换。独立模式下个人空间「知识库与索引」提供当前工作区引擎重启、项目同步和向量维护。所有用户共用安装环境。切换版本会停止已运行的进程，包降级无法回滚引擎数据库，操作前需另行备份。
- 安装由后台执行。刷新或切换页面后可以继续查看阶段、依赖、耗时和结果。写入计数只统计本次计划安装且已写入 RECORD 的包。任务完成后仍需单独核对工作区进程和索引状态。平台服务重启会中断正在执行的安装，需要管理员检查后重新提交。
- **密钥保护**：API 密钥仅以已配置/未配置状态返回；留空密钥输入框会保留已存密钥，`clear_api_key` 字段可将其清除。

---

## 多 Agent 共享记忆

备份并执行 `basic-memory-platform db upgrade` 升级到最新版本。共享项目从 `0006_sharing` 起可用。在「设置中心 → 项目管理」选择「共享项目（初始无成员）」并创建，展开「管理成员」，逐个选择只读、读写或读写和删除。选择「无权限」立即撤销该成员的访问。已创建和未来新建的 Agent 都不会自动加入。归档撤销全部授权，恢复项目后需重新授权。禁用 Agent 暂停访问，重新启用会恢复仍然有效的授权。

Agent 调用 `list_projects` 或 `GET /api/agent/v1/projects` 获取可用项目与权限等级。单项目操作传入明确的项目 ID，联合搜索传入明确的项目列表。详见 [ADR-0004](docs/decisions/0004-shared-projects.md)。

### 网页跨项目搜索

点击顶部「搜索笔记」或按 Ctrl/⌘ + K。默认离线查找当前项目的标题和路径。切到「跨项目搜索」，勾选项目，选择全文、语义或混合检索。点击一条结果会切换到对应项目并打开笔记。同名文件按项目区分。使用索引前在「知识库与索引」查看项目登记和向量就绪情况。

中文验收使用 FastEmbed 的 `BAAI/bge-small-zh-v1.5`（512 维）和 0.35 相似度阈值。这个配置只用于测试，未更改工作区默认值。模型或维度变化后需重新建立匹配的向量索引。参见[交互式后端架构图](docs/backend-architecture.html)。

### Agent 联合搜索与语义检索

在项目同步完成后，Agent 可通过 MCP `search_projects` 或 `POST /api/agent/v1/projects/search` 提交 1–32 个不同的平台项目 ID。Basic Memory 在这个范围内统一检索排序。任一项目不可访问时整次拒绝。每个结果带有所属平台项目 ID，可用它和相对路径继续读取。

单项目 `search_notes` 和 `GET /api/agent/v1/projects/{project_id}/search` 仍默认使用离线的 `local`。两类接口都支持 `indexed` 全文、`vector` 语义和 `hybrid` 混合检索。语义和混合模式要求工作区已配置可用的嵌入模型并完成向量索引。已验证 Basic Memory 1.1.0。参见 [Agent MCP 使用示例](docs/agent-mcp.md#联合检索) 和 [ADR-0005](docs/decisions/0005-agent-search.md)。

## Agent 私有记忆

**[MCP 接入指南 · 为每个智能体配置独立知识库](docs/agent-mcp.md)** 包含 Codex、VS Code 示例和双 Agent 验证。每个智能体分别创建 Agent 并签发凭证，共用 Streamable HTTP 地址 `/mcp/agent`。同一 Agent 的不同凭证访问同一知识库。

升级前备份，按下节执行数据库升级。迁移 `0005_agents` 保留旧项目的 `user_private` 归属，增加 Agent、凭证、审计表和私有项目约束。在「设置中心 → 我的 Agent」创建 Agent，再到「访问凭据」点「签发凭证」。密钥只显示一次。用户管理所有项目，禁用 Agent 会撤销全部凭证并保留文件。归档其项目之前先禁用，恢复后需手动启用和重新签发。

使用 HTTPS 将 Agent 凭证放入 `Authorization: Bearer <token>`。只向 Agent 提供平台地址和该凭证。不要提供人类账号 JWT、宿主机目录或内网运行时端口。Agent 应运行在无法访问平台本机回环服务的独立环境。

1. 调用 `GET /api/agent/v1/projects` 获取唯一可见的平台项目 ID。下表路径均相对于 `/api/agent/v1/projects/{project_id}`。
2. 创建笔记后保存返回的 `sha256`。版本冲突返回 409，重新读取并合并后再提交。凭证无效返回 401，无权访问的项目返回 404。

| 操作 | 接口 | 参数或结果 |
| --- | --- | --- |
| 列表与预览 | GET /notes | 路径、前 240 字和版本 |
| 读取 | GET /notes/{path} | Markdown 正文和版本 |
| 创建 | POST /notes?path=demo.md | JSON `{"content":"# Demo"}` |
| 更新 | PUT /notes/{path} | JSON 提交 content 和 expected_sha256 |
| 删除 | DELETE /notes/{path}?expected_sha256=… | 仅删除指定版本的笔记 |
| 查询 | GET /search?q=Demo | 默认本地匹配。加 `mode=indexed` 使用已同步的 Basic Memory 单项目索引，索引可能滞后，仅返回上游首批结果 |
| 图谱 | GET /graph | 项目内 Markdown 链接 |
| 下载 | GET /export?path=demo.md 或 GET /attachments/{path} | 单篇笔记或不超过 16 MiB 的 PNG、JPEG、GIF、WebP、PDF |

用户管理接口位于 `/api/workspace/agents`，创建时提交 name 和 UUID request_id。签发和轮换可提交含时区的 expires_at。网页签发默认长期有效。操作详情见 `/docs` 与 [ADR-0003](docs/decisions/0003-agent-private-projects.md)。REST 和 MCP 共用项目授权。新建笔记通过同目录硬链接原子发布，笔记卷需支持硬链接。

## ⚀ 快速开始

本次重构需要前后端一起更新。升级已有安装时先停止旧进程，备份平台数据库、用户目录和独立引擎数据库，保留原来的环境变量与签名密钥。执行前端构建和 `basic-memory-platform db upgrade` 后再启动。迁移 `0004_registry` 会检查项目状态、可见范围和默认项目数量，异常时停止，避免自动替用户选择默认项目。

```powershell
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
```

全新安装在空数据目录下启动即可，无需创建 .env、生成签名密钥或手动建表。请使用 CLI 入口，直接运行 uvicorn 加载正式应用不会启动向导。

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\basic-memory-platform
```

打开 <http://localhost:8787>，首次访问进入三步向导。

1. 创建管理员邮箱和密码。仅本机回环监听且直接在本机访问时免安装码。其他情况按页面提示读取数据目录的 `setup.code`，请勿公开。
2. 默认使用 SQLite。选择 PostgreSQL 时填写主机、端口、空平台库、用户及密码。角色需要建库权限，服务器需支持 pgvector 与 pg_trgm，`basic_memory_shared` 必须尚不存在。
3. 选择本地中文 BGE（默认）、本地英文 BGE 或 OpenAI text-embedding-3-small，按需启用本地英文重排序。远程模型会接收笔记和查询，可能产生费用。

点击「完成初始化」会执行版本化迁移并创建首个管理员、工作区和私有项目。服务自动切换到共享模式。登录后台后在「引擎管理」安装 Basic Memory。向导只保存模型选择，下载、密钥验证与索引就绪需分别检查。API 文档位于 `/docs`。

向导生成的 `deployment.json` 含签名密钥和可选的 PostgreSQL 连接信息，模型密钥在 `shared-engine/config/config.json` 中。请限制数据卷访问权限并加密备份。不要同时指定旧部署的数据库或签名变量。重启时读取已保存配置，升级仍须显式执行 `basic-memory-platform db upgrade`。详见 [ADR-0009](docs/decisions/0009-first-run.md)。

> ⚠ **远程访问提示**  
> 如需从远程访问，请先置于 HTTPS 与反向代理之后，再开放注册入口。

---

## ⛠ 配置项

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `BMP_SECRET_KEY` | 向导自动生成 | 仅传统部署手动指定，保留原值。 |
| `BMP_ENGINE_MODE` | 向导使用 shared | 传统部署默认 isolated。 选择独立或共享运行时。启用共享前请阅读下方说明。 |
| `BMP_DATA_DIR` | `./platform-data` | 数据库与用户数据的持久化存储目录。 |
| `BMP_DATABASE_URL` | SQLite 默认路径 | 部署级的数据库设置，同时用于平台元数据与 Basic Memory 后端；详见下文。 |
| `BMP_HOST` | `127.0.0.1` | 服务监听地址。 |
| `BMP_PORT` | `8787` | 服务监听端口。 |
| `BMP_UPDATE_REPO` | `Sustainedg/Memora` | 后台升级读取的发布仓库（`owner/repo`）。私有部署指向自己的仓库。 |
| `BMP_UPDATE_GITHUB_API` | `https://api.github.com` | GitHub API 根地址，GitHub Enterprise 部署改写此项。 |
| `BMP_UPDATE_PROXY` | 空 | 升级下载使用的代理地址；`HTTPS_PROXY` 仍然生效。 |
| `BMP_UPDATE_GITHUB_TOKEN` | 空 | 访问私有发布仓库或提高 API 限额用的令牌。 |

---

## 🔄 平台升级

平台自身以 wheel 发布，一个 wheel 内含已构建的前端，因此单个文件就是一份完整的平台版本。管理员在**系统管理后台 → 平台升级**完成全部操作，普通账号看不到该入口。

1. **检查更新**：读取发布仓库的最新 Release，比较当前运行版本与最新版本。
2. **升级**：下载更新包 → 校验 SHA256 → 解压到数据目录 → 校验内容并在独立解释器中验证导入 → 用新代码执行 `db upgrade` → 切换版本指针 → 原地重启。任一步失败都保留原版本，服务继续运行。
3. **回滚**：指针切回仍然安装的旧版本并重启。服务器保留最近三个版本，另加当前运行的一份。
4. **重启**：单独触发一次原地重启，不改变版本。

升级包以 `sha256:` 行写在 Release 正文里，发布脚本见 `scripts/release.sh`（版本号取自 `pyproject.toml`，要求工作区干净）。升级只替换数据目录里的运行代码，镜像内的安装副本保持不变，容器重建后仍运行管理员安装过的版本。升级前请备份数据目录和平台数据库。详见 [ADR-0011](docs/decisions/0011-platform-self-upgrade.md)。

---

## ⚙ 数据库与部署模式

`BMP_DATABASE_URL` 是面向整个部署的数据库配置，同时作用于平台元数据与 Basic Memory 后端：

- **SQLite（默认）**：独立模式每个账号使用独立的 SQLite 文件，共享模式使用一个独立于平台库的引擎文件。
- **PostgreSQL**：设为 PostgreSQL 连接串后，独立模式按账号建库，共享模式统一预置 `basic_memory_shared`。所用 PostgreSQL 角色需要 `CREATEDB` 权限。

> 用户无法自行选择后端或连接串。

Basic Memory 仅在收到已认证的安装请求后，才会安装到平台管理的 `basic-memory-runtime` 虚拟环境中；升级同样复用该环境。

---

## ⚠ 账号与角色

- 全新平台上的**首个账号**会被赋予管理员角色，可以安装或升级共享的 Basic Memory 运行时。
- 之后注册的账号仅获得工作区访问权限。
- 请只运行**一个平台进程/副本**，以保证首个账号分配与包升级保持串行化。

---

## ◧ 工作区架构

- 两种模式都保留按工作区隔离的 Markdown 目录。独立模式按工作区配置引擎，共享模式由管理员集中维护。
- 独立模式下平台为每个活跃工作区启动一个仅绑定回环地址的 Basic Memory API 进程，并通过需认证的 `/api/workspace/projects/{project_id}/memory/` 路由代理到项目外部 UUID。
- 每个 Project 的路径由平台在所属 Workspace 内生成；用户不能提交任意服务器路径。
- 删除时文件不被清理，默认项目必须先切换为其他项目才可移除。
- 项目管理操作先提交平台数据并登记待同步，再更新引擎配置。启动时重新发布待同步配置，不启动所有空闲引擎。运行中的工作区自动重试项目登记，可在「知识库与索引」手动重试。离线期间可读写本地文件。映射同步成功与向量生成完成是两个独立状态。模型切换先提交后台验证，通过后才保存并重建。遇到 0/56 时请先验证模型，再使用「补齐向量」。远程模型可能接收全部活动项目的笔记并计费。参见[向量索引运行手册](docs/vector-index.md)。
- `workspace` 关系是所有权边界；未来可演变为工作区成员模型，而无需向 Basic Memory 自有表添加租户字段。

---

## 🌐 安全与备份

- 传统环境变量部署保留原有高强度 `BMP_SECRET_KEY`。向导部署妥善保管生成的配置文件。
- 将 `BMP_DATA_DIR` 放在持久化存储上。
- 定期备份该目录，以及通过 `BMP_DATABASE_URL` 配置的 PostgreSQL 数据库。

---

## 🛠 前端开发

独立构建的 TypeScript/Vite 前端位于 `frontend/`，由 FastAPI 应用从打包后的静态资源中提供。本地开发：

```powershell
cd frontend
corepack enable
pnpm install --frozen-lockfile
pnpm dev
```

- Vite 开发服务器默认与平台同源发起 API 请求；本地开发时请把平台运行在 8787 端口，并在 `vite.config.ts` 中配置代理。
- 在 `frontend/` 下运行 `pnpm build` 构建静态资源。
- Docker 构建将前端与 Python 应用拆分为独立阶段。

---

## ⚐ Docker 部署

首次部署无需 .env。默认映射 127.0.0.1:8787，数据保存在命名卷 platform-data。

```powershell
docker compose up -d --build
docker compose exec platform cat /var/lib/basic-memory-platform/setup.code
```

打开 <http://localhost:8787>，输入安装码并完成向导。安装码仅供此次部署使用。已有平台升级时保留原数据卷和配置，停止旧服务并备份后依次运行 `docker compose build`、`docker compose run --rm platform basic-memory-platform db upgrade` 和 `docker compose up -d`。

## 传统环境变量部署切换共享引擎

1. 停止平台并备份平台库、用户目录、原引擎库和配置。仅在受信主机运行单个服务进程。上游 API 不具备平台权限校验，不能将其端口或目录开放给用户和 Agent。
2. 一起部署新版前后端，在服务环境中设置 `BMP_ENGINE_MODE=shared` 后启动。沿用原有平台迁移流程，无新表。共享目录为 `BMP_DATA_DIR/shared-engine`，使用独立 SQLite 库或 PostgreSQL 的 `basic_memory_shared` 库。旧个人配置和索引保留，不导入密钥。原 Markdown 文件在原位置参与重新索引，先确认所有租户同意所选模型的数据处理方式。
3. 后台自动尝试启动已安装引擎并重新登记项目。到 `/admin/engine/settings` 检查模型、索引、重排序和同步设置。部分配置需在 `/admin/engine` 重启后生效。模型变更提交全平台验证与重建任务，远程服务可能接收所有工作区的内容并产生费用。任务失败后检查已生效设置和进度，必要时重新全量重建。维护时索引搜索可能不可用。
4. 检查两账号同路径笔记、索引命中和拒绝越权。共享模式关闭两种通用代理和个人维护接口，管理员配置使用 `/api/admin/engine/setup/*`，索引任务使用 `/api/admin/engine/vector-job`。内容仍使用平台项目接口。参见 [ADR-0008](docs/decisions/0008-shared-engine.md)。
5. 回退时停服，将模式改回 `isolated` 并启动同版平台，等待个人项目重新登记。保留共享目录及模式标记直到回退完成。旧索引可能需重建，文件内容如需回滚须用备份。切换模式前等待所有维护结束。

用已安装的官方包验证时，设置 `BMP_TEST_RUNTIME_ROOT` 指向包含 basic-memory-runtime 的目录，运行 `python -m unittest discover -s tests -p test_shared_engine.py`。另设 `BMP_TEST_SHARED_VECTORS=1` 可运行模型与重建验收，可能下载 FastEmbed 模型。测试只从安装目录选用解释器，测试账号、数据库、配置和笔记写入临时目录。

### 共享维护接口变更

管理员提交 `POST /api/admin/engine/restart` 后获得 HTTP 202 和任务 ID，通过 `GET /api/admin/engine/vector-job` 的 job 字段查看结果。operation 为 restart 或 index，任务冲突返回 409。重启与索引共用最近一次任务记录，刷新页面可恢复查看。共享维护期间项目创建、归档、恢复与同步可能排队。

向导首次创建 PostgreSQL 引擎库需要建库和重命名自有数据库的权限。中断后保留数据卷内的 engine-provision.json，用相同的平台库和数据库账号重试。若标识不匹配，先核对数据库归属和备份，禁止覆盖未知库。详见 [ADR-0010](docs/decisions/0010-maintenance.md)。
