<div align="center">

<img src="docs/assets/branding/logo-mark.svg" alt="Memora" width="96" height="96" />

# Memora

**开箱即用的自托管记忆平台 —— 给你的 AI 一份真正属于它自己的长期记忆。**

用浏览器就能安装、配置和管理记忆引擎，写笔记、做检索、接 Agent，全部在自己的服务器上跑。

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue](https://img.shields.io/badge/Vue-3-42b883?logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![Release](https://img.shields.io/badge/release-0.0.4-8b5cf6)](https://github.com/Sustainedg/Memora/releases)

[🚀 三分钟上手](#-三分钟上手) · [🧩 核心概念](#-核心概念) · [❓ 常见问题](#-常见问题) · [📚 文档索引](#-文档索引)

</div>

---

## 💡 这是什么？

大模型本身没有记性 —— 每次对话结束，它就"失忆"了。想让它记住你的项目资料、偏好和历史笔记，你得自己搭一套东西：

- 找个地方存 Markdown 笔记
- 装个嵌入模型，把笔记变成能语义搜索的向量
- 写个服务，让 AI 通过 API 读写这些笔记
- 再加登录、权限、备份、升级……

**Memora 把这些全部打包好了。** 你只需要一个浏览器，就能得到一整套能用的记忆系统。

> **📌 设计边界**
> Memora 本身**不包含**记忆引擎的源码，且平台只锁定并验证单一的 Basic Memory 版本（当前 `1.1.0`），管理员不再从 PyPI 选择版本。Docker 镜像内置独立的只读引擎虚拟环境（`/opt/memora-engine`），启动即可用；Windows/Linux 本机首次启动或 Memora 升级后会在后台自动同步锁定版本到平台管理的虚拟环境。引擎版本随 Memora 发版统一升级，平台保持干净。

---

## 📑 目录

| 想做什么？ | 直接跳到 |
| --- | --- |
| 我是新手，想快点跑起来 | [🚀 三分钟上手](#-三分钟上手) |
| 我不太懂"工作区""项目"是什么 | [🧩 核心概念](#-核心概念) |
| 我已经部署过了，要升级 | [🔄 从旧版本升级](#-从旧版本升级) |
| 我要做全新重建 / 迁移演练 | [🧪 全新部署演练手册](#-全新部署演练手册) |
| 我想把 AI（Claude Code / Codex 等）接进来 | [🤖 接 Agent](#-接-agent) |
| 我要放到服务器上长期跑 | [🐳 Docker 部署](#-docker-部署) |
| 我要改代码 / 参与开发 | [👨‍💻 开发者指南](#-开发者指南) |
| 我遇到报错 | [❓ 常见问题](#-常见问题) |
| 我想调参数 | [⚙️ 配置项](#-配置项) |
| 我想看版本更新记录 | [📝 版本记录](#-版本记录) |

---

## 🧩 核心概念

只有五个词，看懂就能上手：

| 词 | 大白话解释 |
| --- | --- |
| **引擎（Engine）** | 真正干活的记忆引擎，负责存笔记、算向量、做检索。由管理员统一安装和升级。 |
| **工作区（Workspace）** | 一个账号的私人地盘。默认每人一个，互不可见。 |
| **项目（Project）** | 工作区里的一组笔记，相当于一个文件夹 + 一个独立知识库。可以设为私有，也可以共享给同事或 Agent。 |
| **笔记（Note）** | 一篇 Markdown 文档。可以用 `[[双链]]` 互相引用，平台会自动生成知识图谱。 |
| **Agent** | 你的 AI 助手（比如 Claude Code）。在平台里给它建个号、发个凭证，它就能读写笔记了。 |

> 🔍 **关系图**：`平台` → `工作区` → `项目` → `笔记`；`Agent` 通过凭证访问被授权的 `项目`。

---

## 🚀 三分钟上手

### 方式一：Docker（推荐，最省事）

只要你装过 Docker，三条命令就够了。

```bash
git clone https://github.com/Sustainedg/Memora.git
cd Memora
docker compose up -d --build
```

等构建跑完，打开 <http://localhost:8787>。

首次访问需要一个**安装码**，用这行命令拿到：

```bash
docker compose exec platform cat /var/lib/memora/setup.code
```

把安装码填进网页，就能进入初始化向导了。

> 💡 **安装码是什么？** 防止别人在你初始化之前抢先占用你的平台。只有本机回环访问时可以跳过，远程访问必须输入。

---

### 方式二：本地源码运行（想改代码就看这个）

需要 **Python 3.12+**。

```bash
git clone https://github.com/Sustainedg/Memora.git
cd Memora

python -m venv .venv
source .venv/bin/activate          # Windows 用：.venv\Scripts\activate
pip install -e .
memora
```

看到服务启动后，打开 <http://localhost:8787>，跟着向导走完三步就行。

> ⚠️ **别用 `uvicorn memora.app:app` 直接跑。** 正式入口是 `memora` 命令，只有它才会启动首次初始化向导。

---

### 🧭 初始化向导：三步

| 步骤 | 名字 | 你要做什么 | 说明 |
| --- | --- | --- | --- |
| 1 | **管理员** | 设一个邮箱和密码 | 这个账号就是管理员，可以安装引擎、升级平台。其他注册的账号只是普通用户。 |
| 2 | **数据存储** | 选 SQLite 或 PostgreSQL | 默认 SQLite，**零配置，直接下一步**。PostgreSQL 需要你先建空库，且账号要有 `CREATEDB` 权限。 |
| 3 | **知识检索** | 选嵌入模型 | 默认**本地中文 BGE**（`BAAI/bge-small-zh-v1.5`），完全离线、不花钱。也可以选本地英文 BGE 或 OpenAI `text-embedding-3-small`。 |

点「完成初始化」后，平台会自动建表、创建管理员账号、生成你的第一个私有项目。

> 🌏 **用远程模型会花钱。** OpenAI 之类的服务会收到你的笔记内容并计费。不确定就用默认的本地中文模型。

初始化完成后，Docker 镜像内置的引擎立即可用；本机首次启动或升级后会在后台自动同步平台锁定的 Basic Memory 版本。登录管理后台在 **系统管理后台 → 平台概览** 可查看版本、任务 ID 与进度；后台不提供同步、重试或取消按钮，需要重试时请联系部署维护人员按运维手册执行受控重启。

---

## ✨ 功能一览

### 📝 知识工作台（`/app`）

打开就是笔记编辑器，Obsidian 的味道：

- **左栏** 切换项目、浏览文件夹
- **中间** 直接编辑 Markdown
- **右栏** 实时显示知识图谱、反向链接和出站链接
- 输入 `[[` 自动补全当前项目的笔记路径
- 按 `Ctrl` / `⌘` + `K` 唤起搜索，支持全文、语义和混合检索

### 👥 多用户与权限

- 每个账号一个**工作区**，互不可见
- 一个工作区可以有多个**项目**
- 项目可设为**私有**，或**共享**给指定成员（只读 / 读写 / 读写删除）
- **首个注册的账号自动成为管理员**，之后的账号都是普通用户

### 🤖 Agent 接入

- REST API 和 MCP 协议都支持，Claude Code、Codex、VS Code 都能接
- 每个 Agent 独立账号、独立私有知识库，也能共享项目
- 凭证**只显示一次**，可随时吊销

### ⚙️ 设置中心（`/app/settings`）

个人资料和头像、空间统计、项目管理、Agent 管理、访问凭据、工作区设置、检索与索引参数、引擎同步 —— 全在这里。项目管理页支持修改项目名称：默认只改显示名，勾选「同时修改项目目录」才会移动文件夹；目录迁移会提示单库同步路径、目标占用、大小写临时中间名和共享引擎短暂停用等影响，状态不明时停止且不覆盖已有内容。项目管理页底部的"同步根目录"面板显示每个项目的**相对路径**和目录状态（缺失 / 异常 / 待同步 / 已归档 / 就绪），可一键复制用于 NAS 同步 —— 只复制相对路径，不含任何服务器上的绝对路径。

已在 Basic Memory 登记的项目迁移时会沿用原项目 ID。若引擎原先处于停止状态，平台会短暂启动它来更新路径。若登记超时，可在原工作区重试同步。若旧目录重新出现、目标有新写入或目录被替换，平台会暂停人类和 Agent 访问。请保留两端文件并核实来源，避免覆盖。

**在 Obsidian 或同步工具里删除、改名了项目文件夹怎么办？** 刷新后，目录不可用的项目会从笔记切换和搜索范围中移出，仍可在「设置中心 → 我的项目」管理。其他项目可以继续读写本地笔记、查看图谱。已登记目录缺失可能暂停同一引擎的启动和索引检索，共享模式下会影响其他用户的索引功能。

1. 暂停同步，先检查服务器挂载和同步状态。若只是临时离线，恢复原目录后刷新，不要新建同名空目录。
2. 确认是有意删除的空项目时，在项目管理页选择「归档」。默认项目需先将其他可用项目设为默认。平台无法仅凭目录消失区分删除、改名和短暂离线，因此保留登记直到本人确认。
3. 如果改了目录名，在「同步根目录」面板中找到原项目，选择「重新关联」。平台只列出目录身份和文件摘要与原项目一致的候选。同步工具若以复制加删除的方式改名，可能没有匹配项。此时请离线核对并恢复原目录，避免未知内容继承原有授权。关联成功保留平台项目 ID。引擎暂时不可用时可在原工作区重试同步。

### 🛡️ 系统管理后台（`/admin`）

只有管理员能进，普通用户在用户网站里看不到入口：

- **平台概览**：用户数、工作区数、笔记数、存储占用、向量就绪度，以及 Basic Memory 当前版本、平台锁定版本、环境来源（内置引擎/受管环境/兼容环境）、同步进度、任务 ID、失败/维护原因与指针/维护告警。页面完全只读：不提供选版、同步、重试或取消按钮，失败/阻断时提示保留恢复现场并联系部署维护人员。引擎切换先准备候选环境，跨版本升级前生成并核验可恢复点，业务复验失败会自动恢复旧版本，无法完整恢复时保持维护阻断并给出恢复指引。
- **共享引擎设置**（shared 模式）：配置模型、索引与重排序，并保留共享引擎重启、补齐向量和全部重建维护入口。
- **平台升级**：检查更新、升级、回滚、原地重启

> 「引擎管理」页与选择版本 UI 已移除，旧书签 `/admin/engine` 会自动跳转到 `/admin`。旧客户端调用 `POST /api/installation/install`、`/upgrade`、`/cancel` 会按权限收到未登录 401、普通成员 403、管理员 410（禁止缓存，提示「引擎随平台版本交付，请联系部署维护人员。」），且不产生任何任务或文件副作用；请随平台 wheel 更新前端并停止重试。管理员只读查询 `GET /api/installation`、`/job`、`/local` 与 `/api/admin/engine/status` 保持不变。

### 📜 笔记版本历史

平台编辑器保留最近 30 次修改前的快照。老版本先载入编辑器，**确认保存**才会覆盖当前正文 —— 不会一不小心就把内容改没了。

---

## ❓ 常见问题

<details>
<summary><b>打开 8787 端口显示"拒绝连接"？</b></summary>

服务还没起来，或者用了错误的地址。检查一下：

```bash
# 本地运行
ps aux | grep memora          # macOS / Linux
# Docker 运行
docker compose logs -f platform
```

Docker 默认只绑定 `127.0.0.1`，也就是说**只有本机能访问**。想让局域网其他机器访问，要改 `compose.yaml` 里的端口映射。
</details>

<details>
<summary><b>端口被占用了怎么办？</b></summary>

换个端口即可：

```bash
MEMORA_PORT=9000 memora          # macOS / Linux
```

Windows PowerShell 用：

```powershell
$env:MEMORA_PORT=9000; memora
```

Docker 的话改 `compose.yaml`：把 `"127.0.0.1:8787:8787"` 改成 `"127.0.0.1:9000:8787"`（右边那个是容器内端口，别动）。
</details>

<details>
<summary><b>安装码在哪里？</b></summary>

在数据目录下的 `setup.code` 文件里。

- Docker：`docker compose exec platform cat /var/lib/memora/setup.code`
- 本地：数据目录默认是 `./platform-data`，文件就是 `./platform-data/setup.code`

初始化完成后这个文件会被自动删除。
</details>

<details>
<summary><b>忘了管理员密码怎么办？</b></summary>

目前没有"找回密码"入口，只能重置 —— 也就是**重新初始化一遍**：

1. 停掉服务
2. **把整个数据目录改名备份**（例如 `platform-data` → `platform-data.bak`）
3. 新建一个空的数据目录，启动 `memora`
4. 打开网页，重新走一遍向导
5. 想找回旧数据：停服 → 把旧目录换回来 → 再启动

> ⚠️ 密码是**单向哈希**存的，平台自己也没法还原成原文，所以只能重新初始化。重置会**新建一个空白平台**，原来的工作区、笔记和用户都在备份目录里，不会丢。
>
> 💡 提示：向导要求数据目录是**空的**才会启动。如果你只是删掉了 `deployment.json`，服务会报 "Data directory is not empty" —— 正确做法是把整个目录移走。
</details>

<details>
<summary><b>搜索搜不到东西？</b></summary>

按顺序排查：

1. **项目同步了吗？** 到「设置中心 → 知识库与索引」看项目登记状态。
2. **向量索引就绪了吗？** 语义和混合检索必须先建好向量索引。页面会显示就绪度，不齐就用「补齐向量」。
3. **模型换过吗？** 换模型后向量维度会变，旧索引必须重建。
</details>

<details>
<summary><b>引擎安装失败？</b></summary>

到 **系统管理后台 → 平台概览** 看具体哪一步失败、任务 ID 与恢复状态；后台不提供同步、重试或取消操作，请联系部署维护人员按服务器/容器运维流程处理。常见的：

- **网络或镜像源问题** —— 服务器访问不了 PyPI，可配置 `PIP_INDEX_URL` / `MEMORA_ENGINE_PIP_INDEX_URL` 使用国内镜像源，或配置 `HTTPS_PROXY`/`HTTP_PROXY`/`MEMORA_UPDATE_PROXY`（见 [配置项](#-配置项)）；下载或安装长时间无输出且无新包落盘时平台会按空闲超时（默认 300 秒）自动中止，不再被 900 秒总时长一刀切误杀
- **安装任务未完成/被取消** —— 任务阶段与错误原因会持久保存；旧任务的受控重试由部署维护人员通过一次性启动参数完成，后台不再提供重新提交或取消接口
- **磁盘空间不足** —— 引擎和模型都要占空间
- **候选版本未通过兼容预检** —— 未通过（或升级组合的跨版本能力未验证）时不会切换，候选环境会被清理
- **无法生成可验证恢复点** —— 有迁移风险的切换会被拒绝，原引擎保持不变（例如 PostgreSQL 暂不支持本地可验证数据库快照）。PostgreSQL 首次安装仅在共享配置、部署地址与建库日志一致且实际目标库 `basic_memory_shared` 的 OID、所有者及空库状态核验通过时跳过恢复点；数据库已有表、同名库被替换、配置偏离、权限不足或建库日志缺失/损坏时都按已有数据处理，原库、指针和建库日志保留不动。恢复点已在切换前核验但重启时缺失或损坏（含升级、已有旧版本或维护中的任务）时不会退化为首次安装，而是保留当前指针、候选和残留现场并进入维护阻断；成功终态可靠落盘后才清理恢复点，终态落盘失败会保留维护与可核验现场或由重启按恢复点恢复。损坏的建库日志在同版引擎已激活清理时也会保留原文件，仅结构有效的过期日志会被清理
- **业务复验失败** —— 平台会停止新引擎并按恢复点自动恢复旧版本、配置、数据库和项目文件；若无法完整恢复会进入维护阻断，请暂停同步和写入，按最近备份恢复服务器数据后重启平台并查看恢复指引。发布前会持久化本次完整指针摘要作为任务证据；恢复前及最终替换/删除指针前都会复核当前指针仍属于本任务：无法确认归属或出现外部变化时保留当前指针、恢复点和候选现场并进入维护阻断，不会自动覆盖外部指针。引擎数据库地址无法解析时启动同步会跳过并保留配置与日志，不探测该地址、不影响管理面启动，也不会把 PostgreSQL 当作首次安装
- **平台服务重启打断了任务** —— 任务会标记中断阶段，不会自动重放安装、切换或迁移；切换前中断时原引擎保持有效，切换后中断会按已核验恢复点和指针归属判断安全恢复（含原子替换成功但任务状态尚未落盘的窗口）或进入维护阻断；发现外来指针/无法确认归属时同样保留现场并阻断，需管理员核对后重新提交

</details>

<details>
<summary><b>能只在内网用，不暴露到公网吗？</b></summary>

能，而且**推荐这么做**。默认就是 `127.0.0.1` 监听，公网访问请放在反向代理和 HTTPS 后面，并把 `/login`、`/app`、`/admin` 及其子路径都转发到平台服务。

> 🚨 **安全提醒：** 上游引擎 API 自己**没有权限校验**。绝对不要把它的端口或数据目录直接开放给用户和 Agent。
</details>

---

## ⚙️ 配置项

**绝大多数人不需要动这些** —— 走初始化向导就够了。以下只给需要自定义部署的人看。

所有变量都以 `MEMORA_` 开头。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `MEMORA_SECRET_KEY` | 向导自动生成 | 签名密钥。**传统部署**才需要手动指定，一旦定下就别改。 |
| `MEMORA_ENGINE_MODE` | 向导使用 `shared` | 引擎运行模式：`isolated`（每个工作区各用各的）或 `shared`（全平台共用一个）。传统部署默认 `isolated`。 |
| `MEMORA_DATA_DIR` | `./platform-data` | 数据库和用户数据的存放目录，**要放到有持久化存储的地方**。 |
| `MEMORA_DATABASE_URL` | SQLite 默认路径 | 数据库连接串，同时作用于平台元数据和记忆引擎后端。 |
| `MEMORA_HOST` | `127.0.0.1` | 监听地址。 |
| `MEMORA_PORT` | `8787` | 监听端口。 |
| `MEMORA_MCP_ORIGIN` | 空 | Agent MCP 对外暴露的 HTTPS 源地址（反代后面，不能带路径）。 |
| `MEMORA_UPDATE_REPO` | `Sustainedg/Memora` | 后台升级读取的发布仓库（`owner/repo`）。私有部署改成你自己的。 |
| `MEMORA_UPDATE_GITHUB_API` | `https://api.github.com` | GitHub API 根地址，GitHub Enterprise 部署需要改。 |
| `MEMORA_UPDATE_PROXY` | 空 | 升级下载用的代理地址；`HTTPS_PROXY` 依然生效。 |
| `MEMORA_UPDATE_GITHUB_TOKEN` | 空 | 访问私有仓库或提高 API 限额用的令牌。 |
| `MEMORA_AUTO_SYNC_ENGINE` | 空（真实 CLI 默认开启） | Windows/Linux 启动后后台同步锁定 Basic Memory 版本；设为 `0`/`false` 可关闭。Docker 内置引擎无需下载；直接导入 `memora.app` 的离线测试默认关闭。 |
| `MEMORA_ENGINE_PIP_INDEX_URL` | 空 | 引擎安装使用的 PyPI 镜像源（子进程 `PIP_INDEX_URL`；已显式设置 `PIP_INDEX_URL` 时不覆盖）。 |
| `MEMORA_ENGINE_INSTALL_IDLE_TIMEOUT` | `300` | 安装命令无输出且无新包落盘的空闲超时（秒，最低 30），超时标记 `idle_timeout` 并自动中止。 |
| `MEMORA_ENGINE_INSTALL_TIMEOUT` | `7200` | 单次安装总时长安全上限（秒），设为 `0` 表示仅受空闲超时约束。 |
| `MEMORA_ENGINE_RETRY_JOB_ID` | 空 | **一次性部署重试参数**：仅在受控重启时传入最近一次失败/回滚/中断任务的 ID，启动后撤下；不写入仓库或长期保留，格式或状态不符会被忽略。见下文「引擎同步与部署侧重试」。 |

> 🪞 **国内镜像与代理**：Docker 构建时可传 `--build-arg PIP_INDEX_URL=https://mirrors.example/simple`；运行时也可在 `.env` 中设置 `PIP_INDEX_URL`、`HTTPS_PROXY`、`HTTP_PROXY`（`compose.yaml` 已透传）。已显式设置的 `PIP_CACHE_DIR`、`PIP_INDEX_URL`、`HTTPS_PROXY`/`HTTP_PROXY` 优先于平台自动注入；安装缓存持久化在数据目录的 `pip-cache/` 下，重启不丢失。

> 🔄 **从旧版本升级来的？** 老的 `BMP_` 前缀仍然可以读取，`.env` 不用急着改。等下一轮大版本会彻底移除。

### 引擎同步与部署侧重试

Basic Memory 版本随 Memora 发布交付，管理后台展示当前版本、锁定版本、环境来源、同步进度与失败/维护原因；平台不会从后台选择版本，也不要求删除 `installation.json` 或手改引擎指针。

1. **查看任务 ID**：在 **系统管理后台 → 平台概览** 的「最近任务」查看任务 ID 与状态，或通过管理员只读接口 `GET /api/installation/job` 读取最近任务对象的 `id` 与 `status`（响应带 `Cache-Control: no-store`）。先处理网络、磁盘空间、依赖或镜像源问题；后台页面不提供同步或取消按钮。
2. **原生服务（systemd 等）**：由服务管理器或启动脚本仅对本次重启临时注入 `MEMORA_ENGINE_RETRY_JOB_ID='<任务ID>'`；启动后通过 `GET /api/installation/job` 确认新任务 `id` 已创建且安全到达终态（`status` 不再为 `running`），再移除该变量并按正常方式重启/保持。看到新 ID 就重启会打断安装或切换。不要把该变量写进仓库、`.env` 长期配置或持久部署文件。
3. **Docker**：为一次受控重启传入环境变量，待新任务安全到达终态后再撤下临时覆盖值并重建实例：
   ```bash
   MEMORA_ENGINE_RETRY_JOB_ID='<任务ID>' docker compose up -d --force-recreate platform
   # 轮询管理员只读 GET /api/installation/job：确认新任务 id 已创建且 status 已离开 running
   docker compose up -d --force-recreate platform   # 不传临时覆盖值，重建容器撤下参数
   ```
   仅取消 shell 变量不会改变已创建容器的环境，必须重建实例才算撤下；旧参数保留期间也不能再次触发同一任务，但仍应在任务到达终态后撤下。
4. **规则与限制**：重试参数只匹配启动前已落盘的最近终态任务 ID，仅接受 `failed`（含历史 `cancelled`）、`rolled_back` 或 `interrupted` 且未切换指针、已完整恢复、无维护阻断和候选残留的任务；旧任务的版本/动作/候选环境不会被复用，新任务总是同步当前平台锁定版本并获得新 ID。过期、格式错误或与当前状态不匹配的 ID 不会触发额外任务，也不会抑制后续发版的正常同步；旧参数保留期间也不能再次触发同一任务。总开关关闭时需按部署策略临时开启 `MEMORA_AUTO_SYNC_ENGINE=1`。维护阻断状态下该参数不能绕过阻断，请保留恢复现场并按服务器备份或旧镜像恢复；未决状态（恢复阶段候选清理失败、终态写入失败或任务仍残留候选/已切换指针）会阻止包括旧 Web 写入口在内的任何新任务并保持原安装记录不变，需先核对现场。平台 wheel 回滚不等于引擎数据回滚。

---

## 🗄️ 部署模式

`MEMORA_ENGINE_MODE` 决定引擎怎么跑：

| 模式 | 引擎数量 | 适合谁 | 特点 |
| --- | --- | --- | --- |
| `isolated`（独立） | 每个工作区一个 | 每个人都想自定义自己的模型和密钥 | 完全隔离，开销大 |
| `shared`（共享） | 整个平台一个 | 团队、多人共用 | 管理员统一维护，成本低，**向导默认就是这个** |

### 传统部署切换到共享模式

1. **停服 + 全量备份**（平台库、用户目录、原引擎库、配置）。只在受信主机上跑单个进程。
2. 设置 `MEMORA_ENGINE_MODE=shared` 后启动。共享目录是 `MEMORA_DATA_DIR/shared-engine`，用独立 SQLite 库或 PostgreSQL 的 `basic_memory_shared` 库。旧笔记仍在原位置，会重新索引 —— **先确认所有租户都同意所选模型的数据处理方式**。
3. 后台自动启动引擎并重新登记项目。到 `/admin/engine/settings` 检查模型、索引、重排序和同步设置。
4. 验收：两个账号同路径笔记互不干扰、索引能命中、越权访问被拒。
5. **回退**：停服 → 改回 `isolated` → 启动同版平台。**在回退完成前不要删共享目录和模式标记。**

> ⚠️ 切换模式前请等所有维护任务结束。维护期间索引搜索可能不可用。

---

## 🔐 安全与备份

### 安全清单

- [x] **默认只监听本机**（`127.0.0.1`），外网访问必须套 HTTPS + 反向代理
- [x] **首个账号自动成为管理员**，之后注册的账号只有工作区权限
- [x] **API 密钥只返回"已配置/未配置"**，永远不回显明文
- [x] **Agent 凭证独立于人类 JWT**，可单独吊销
- [x] **只跑一个平台进程/副本**，保证首账号分配和包升级串行化
- [ ] ⬜ 限制数据卷访问权限，备份要加密
- [ ] ⬜ 定期检查 `setup.code` 已删除

### 备份什么

| 要备份的东西 | 在哪 |
| --- | --- |
| 平台数据目录 | `MEMORA_DATA_DIR`（默认 `./platform-data`） |
| PostgreSQL 数据库 | 通过 `MEMORA_DATABASE_URL` 配的那个库 |
| 向导生成的配置 | 数据目录下的 `deployment.json`（含签名密钥） |
| 引擎密钥 | `shared-engine/config/config.json` |

> 📦 **备份 `deployment.json` 时记得它含签名密钥**，别丢，也别泄漏。

---

## 🔄 平台升级

平台自己也是以 wheel 发布的，**一个 wheel 就是一整个完整版本**（里面已经打包好前端）。管理员在 **系统管理后台 → 平台升级** 里完成全部操作，普通账号看不到这个入口。

整个过程：

1. **检查更新** —— 读取发布仓库的最新 Release，和当前版本比较
2. **升级** —— 下载 → 校验 SHA256 → 解压 → 验证导入 → 执行数据库迁移 → 切换版本指针 → 原地重启
3. **回滚** —— 指针切回仍然安装着的旧版本并重启（服务器保留最近三个版本）
4. **重启** —— 只重启，不改版本

**每一步失败都会保留原版本，服务继续运行。** 升级只替换数据目录里的运行代码，镜像里的安装副本不变 —— 所以容器重建后，跑的还是管理员装过的那个版本。

> 💡 升级前记得备份数据目录和平台数据库。发布脚本见 `scripts/release.sh`（版本号取自 `pyproject.toml`，要求工作区干净）。

---

## 🔄 从旧版本升级

如果你是从改名前的版本升上来的：

```bash
# 1. 停掉旧服务
# 2. 备份：平台数据库、用户目录、引擎数据库
# 3. 升级数据库结构
memora db upgrade
# 4. 重新启动
memora
```

**几个要点：**

- 旧命令 `basic-memory-platform` 依然能用 —— 改名只是换了个名字，行为没变
- 老的 `BMP_` 环境变量依然能读
- 老的 `basic_memory_platform` 包随发行版一起提供，`import basic_memory_platform` 和 `python -m basic_memory_platform.cli` 仍然可用
- 但**新代码请一律用 `memora`**

> 📖 升级操作见 [ADR-0011](docs/decisions/0011-platform-self-upgrade.md)，改名范围与兼容层见 [ADR-0012](docs/decisions/0012-memora-rename.md)。

---

## 🧪 全新部署演练手册

本节面向**全新重建 / 数据目录迁移**场景：把平台部署到一个新的空数据目录（或新卷、新数据库），而不是复用旧目录。目标布局见 [ADR-0013](docs/decisions/0013-fresh-storage-layout.md)。演练全程在**隔离环境**进行（临时目录 + 临时数据库），不要在正式环境上直接操作。

### 第 1 步：隔离旧部署

- **暂停旧实例**：停掉旧服务进程和所有旧同步任务，演练期间不要让新旧两套平台同时写同一批目录。
- **新实例用全新的空数据目录 + 空数据库**，不要把旧卷挂进新实例。
- ⚠️ **遗留目录回退行为**：当 `MEMORA_DATA_DIR` 指向的目录中还没有 `deployment.json` 和 `platform.db`，而旧版遗留目录 `/var/lib/basic-memory-platform` 里存在其中任一文件时，平台会**自动回退到遗留目录**（见 `data_root()` 的遗留回退逻辑）。所以：
  - 演练目录不要与遗留目录并存于同一台机器上未做隔离时直接启动；
  - 只有新目录中已经出现 `deployment.json` 或 `platform.db` 才会以新目录为准，单独的 `setup.code` 不算；
  - 拿不准时先把遗留目录移走/隔离，再显式设置 `MEMORA_DATA_DIR` 并核对实际生效的数据目录。
- **平台永远不会自动清空数据库或目录**。遇到旧目录、挂载错误、凭据缺失等情况会直接停止并报错，需要人工处理 —— 不要指望重启会"自愈"。

### 第 2 步：按部署模式初始化

**方式 A：初始化向导（推荐）**

在一个空数据目录里直接运行 `memora`（不设置 `MEMORA_SECRET_KEY` / `MEMORA_DATABASE_URL` / `MEMORA_ENGINE_MODE` 等覆盖项），打开网页输入安装码（`setup.code`），按向导三步完成。注意：

- 向导创建的部署固定使用 **shared 引擎模式**；
- 数据目录**非空**（除了 `lost+found`）时向导拒绝启动，报 "Data directory is not empty"；
- 向导凭据与环境变量覆盖项**不能混用**，同时提供会报 "Do not mix wizard credentials with deployment overrides"。

**方式 B：显式隔离配置（脚本化部署）**

先准备好空数据库（PostgreSQL 用户请使用独立的临时实例，例如 `MEMORA_TEST_SETUP_POSTGRES_URL` 指向的一次性测试库），然后：

```bash
export MEMORA_DATA_DIR=/srv/memora-data          # 全新空目录
export MEMORA_DATABASE_URL=...                   # 平台数据库连接串
export MEMORA_SECRET_KEY=...                     # 至少 32 字节的签名密钥

memora db upgrade                                # 在空库上建立全部表结构
memora                                           # 启动平台并注册账号
```

显式配置**不会**生成 `deployment.json` 或 `setup.code`；缺 `MEMORA_SECRET_KEY` 但给了其他覆盖项时会报 "Existing deployment requires MEMORA_SECRET_KEY"，`MEMORA_ENGINE_MODE` 只接受 `isolated` / `shared`。

### 第 3 步：核对目录布局

初始化完成后逐项检查（`$DATA` 是数据目录，`$UID` 是用户 ID）：

| 检查项 | 期望 |
| --- | --- |
| 用户根 `$DATA/users/$UID/` | 只有 `config/` 和 `project/` 两项，无 `notes/`、`projects/` |
| 首个项目 | 每个账号（管理员和第二个注册用户）各自恰好一个默认项目，目录为 `$DATA/users/$UID/project/个人知识库/` |
| 用户配置 | `$DATA/users/$UID/config/basic-memory/config.json` 中 `projects.main` 指向自己的初始项目目录 |
| 共享引擎（shared 模式） | `$DATA/shared-engine/config/config.json` 中 `main` 指向 `$DATA/shared-engine/notes`，业务项目以 `p_<Project UUID>` 登记 |
| 配置与项目 | `config/` 与 `project/` 是同级目录，项目目录全部在同步根 `project/` 之下 |

### 第 4 步：安装并验证 Basic Memory

平台已锁定真实 BM 版本：Docker 镜像内置引擎直接可用，本机在 **系统管理后台 → 平台概览** 只读查看启动后台同步的进度与任务 ID；后台不提供同步、重试或取消按钮，也无需也不能手动选择其他版本。需要重试时请联系部署维护人员通过一次性启动参数重启处理：

1. 安装完成后确认共享引擎或各独立引擎正常启动；
2. 共享模式下确认共享 `main` 绑定到空的 `shared-engine/notes`，每个业务项目都登记为独立条目；
3. 记录本次安装的引擎版本和各项目 ID / 目录摘要，供第 5 步对比。

### 第 5 步：验证持久化

- **同卷重启**：停服后用同一个数据目录 + 同一个数据库重新启动 —— 不应再次进入向导，不产生重复账号、重复项目、重复目录或新 UUID。
- **中断恢复**：初始化中途被打断（例如首次提交事务前进程退出）后重新启动，平台**不会**自动完成初始化：页面会显示上次被中断，需要重新填写并提交一次初始化表单，才会由既有的 `deployment.pending` 恢复逻辑接着完成或从空库重新开始，不重建已存在的结构。
- 数据目录非空但没有可用部署配置、缺少必需密钥或配置无法解析时，平台会**启动失败并明确报错**；不过符合第 1 步遗留目录回退规则的旧部署**可能被自动加载**，不能仅凭启动成功判断挂载目录符合预期。先核对实际生效的数据目录和部署配置再继续，任何情况下都不要手动删库"解决"。

### 第 6 步：建立同步

- 同步根是**相对路径** `users/<User.id>/project/`，实际绝对路径由部署端把该相对路径映射到宿主机（NAS）目录。每个登录用户可在「设置中心 → 项目管理」页底部的"同步根目录"面板查看并复制自己的**相对路径**（复制的内容只是相对路径，需拼接在你的 MEMORA_DATA_DIR 数据目录下使用）；宿主机映射没有可靠来源时平台只显示相对路径，绝不显示绝对路径。
- 面板同时显示每个项目相对路径与目录状态：`ready`（就绪）、`missing`（目录缺失：暂停同步并检查挂载，恢复原目录及其中的原始文件，不要新建同名空文件夹，也不要删除登记后重建项目）、`conflict`（目录异常，禁止访问）、待同步（登记尚未确认）；归档项目显示为已归档，不参与待同步登记。整库同步包含**归档项目**与 **Agent 项目**的文件夹。
- ⚠️ **旧同步任务不能与新任务同时写**：切换到新平台前必须停掉旧实例和所有旧同步任务，两套写入方同时写同一目录会互相覆盖。
- 首次同步先做**只下载**（客户端目录为空 → 拉取全部内容），验证一致后再开启**双向同步**。两者的测试边界不同：只下载只需验证客户端拿到全部内容且不删除服务端文件；双向同步还必须在一个客户端故意改动、另一个客户端同时改动的情况下验证冲突行为后再放开。
- ⚠️ **绝不同步**：`config/`、任何数据库文件（`memory.db`、`platform.db` 等）、`shared-engine/`、整个 `users/` —— 同步范围只能是每个用户自己的 `project/` 子目录。
- 外部新建的文件夹**不会**自动变成项目；归档项目目录保留在磁盘上但不出现在有效项目映射里，恢复必须走平台内的恢复流程。

---

## 🐳 Docker 部署

首次部署**不需要 `.env`**，默认映射 `127.0.0.1:8787`，数据存在命名卷 `platform-data` 里。

```bash
docker compose up -d --build
docker compose exec platform cat /var/lib/memora/setup.code
```

打开 <http://localhost:8787>，输入安装码，走完向导。

**已有部署要升级时**，保留原来的数据卷和配置，依次执行：

```bash
docker compose build
docker compose run --rm platform memora db upgrade
docker compose up -d
```

---

## 🤖 接 Agent

让 Claude Code、Codex 或其他 AI 助手直接读写你的笔记。

**完整教程**：**[MCP 接入指南](docs/功能文档/agent-mcp.md)** —— 含 Codex / VS Code 配置示例和双 Agent 验证。

**三步搞定：**

1. 在「设置中心 → 我的 Agent」创建 Agent
2. 在「访问凭据」点「签发凭证」—— ⚠️ **密钥只显示一次**，马上存好
3. 把平台地址 + 凭证交给你的 AI

**可用的接口**（路径相对 `/api/agent/v1/projects/{project_id}`）：

| 操作 | 接口 |
| --- | --- |
| 列表与预览 | `GET /notes` |
| 读取 | `GET /notes/{path}` |
| 创建 | `POST /notes?path=demo.md` |
| 更新 | `PUT /notes/{path}`（带 `expected_sha256` 防冲突） |
| 删除 | `DELETE /notes/{path}?expected_sha256=…` |
| 搜索 | `GET /search?q=关键词`（`mode=indexed` / `vector` / `hybrid`） |
| 图谱 | `GET /graph` |

> 🔒 **只把平台地址和该 Agent 的凭证给 AI。** 不要给人账号的登录令牌、宿主机目录或内网端口。Agent 应该跑在访问不到平台本机回环服务的独立环境里。

---

## 👨‍💻 开发者指南

### 项目结构

```text
.
├─ backend/memora/       # 后端服务（Python / FastAPI）
│  ├─ api/               # HTTP 路由与依赖注入
│  ├─ application/       # 业务用例，编排事务
│  ├─ domain/            # 领域模型与授权策略
│  ├─ infrastructure/    # 数据库、存储、运行时
│  └─ migrations/        # Alembic 版本化迁移
├─ frontend/             # 前端界面（Vue 3 / TypeScript / Vite）
├─ compat/               # 改名兼容层（旧包名仍可 import）
├─ tests/                # 自动化测试
├─ docs/                 # 功能文档 / 任务计划 / decisions (ADR)
├─ Dockerfile
├─ compose.yaml
└─ pyproject.toml
```

### 本地开发

需要 **Python 3.12+**、**Node.js 24**、**pnpm 11.25.0**。

```bash
# 后端
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 前端
cd frontend
corepack enable
pnpm install --frozen-lockfile
pnpm dev
```

- Vite 开发服务器默认与平台同源发起 API 请求，本地开发请把平台跑在 8787 端口
- 在 `frontend/` 下运行 `pnpm build` 构建静态资源
- 前端组件测试使用 Vitest、`@vue/test-utils` 与 `happy-dom`（仅开发依赖，用于真实组件挂载、DOM 交互与账号切换回归；均为活跃维护的开源测试工具）
- Docker 构建把前端和 Python 应用拆成了独立阶段

### 跑检查

在仓库根目录执行：

```bash
python scripts/check.py --install   # 首次运行，安装依赖
python scripts/check.py             # 日常运行
```

它会依次跑前端 lint / 格式 / 测试 / 构建，再跑后端 lint 和测试。**改完代码记得跑一遍。**

> 📖 开发前请先读 [编码规范](docs/功能文档/coding-standards.md) 和 [架构说明](docs/功能文档/architecture.md)。

---

## 📚 文档索引

- [业务功能规格](docs/功能文档/features/README.md)（F-01 至 F-10）
- [数据模型](docs/功能文档/data-model.md) · [安全](docs/功能文档/security.md) · [测试](docs/功能文档/testing.md) · [运维](docs/功能文档/operations.md)
- [实施方案索引](docs/任务计划/README.md) · [知识引擎接口化 ADR-0015](docs/decisions/0015-knowledge-engine-interface.md)


### 入门

| 文档 | 讲什么 |
| --- | --- |
| [MCP 接入指南](docs/功能文档/agent-mcp.md) | 把 AI 智能体接进 Memora 的完整步骤 |
| [向量索引运行手册](docs/功能文档/vector-index.md) | 索引怎么建、怎么补、怎么排查 |
| [更新日志（CHANGELOG）](CHANGELOG.md) | 每个版本的新增、变更与修复记录 |

### 架构

| 文档 | 讲什么 |
| --- | --- |
| [前后端架构总览](docs/功能文档/architecture-overview.html) | 模块清单、交互链路、功能矩阵与约束机制 |
| [后端架构图](docs/功能文档/backend-architecture.html) | 可离线打开，按场景看请求路径 |
| [前端架构图](docs/功能文档/frontend-architecture.html) | 可离线打开，模块职责与权限演示 |
| [架构说明](docs/功能文档/architecture.md) | 工作区、项目与授权模型 |
| [编码规范](docs/功能文档/coding-standards.md) | 后端、前端、授权、存储、测试约定 |
| [第一阶段核查](docs/功能文档/phase-one-review.md) | 已验证的行为与验收条件 |

### 架构决策记录（ADR）

关键决策的背景和理由，动手改之前建议先读：

| ADR | 主题 |
| --- | --- |
| [0001](docs/decisions/0001-project-authorization-boundary.md) | 项目作为授权边界 |
| [0002](docs/decisions/0002-installation-jobs.md) | 安装任务的生命周期 |
| [0003](docs/decisions/0003-agent-private-projects.md) | Agent 私有项目 |
| [0004](docs/decisions/0004-shared-projects.md) | 显式共享项目 |
| [0005](docs/decisions/0005-agent-search.md) | Agent 搜索与语义检索 |
| [0006](docs/decisions/0006-frontend-spaces.md) | 前端空间划分 |
| [0007](docs/decisions/0007-vector-lifecycle.md) | 向量索引生命周期 |
| [0008](docs/decisions/0008-shared-engine.md) | 共享引擎模式 |
| [0009](docs/decisions/0009-first-run.md) | 首次运行向导 |
| [0010](docs/decisions/0010-maintenance.md) | 维护任务与幂等 |
| [0011](docs/decisions/0011-platform-self-upgrade.md) | 平台原地升级 |
| [0012](docs/decisions/0012-memora-rename.md) | 平台更名为 Memora 与兼容层 |
| [0013](docs/decisions/0013-fresh-storage-layout.md) | 全新安装的存储布局与 Basic Memory 升级边界 |
| [0014](docs/decisions/0014-project-rename-relocation.md) | 项目改名与目录迁移任务 |
| [0017](docs/decisions/0017-pinned-engine-delivery.md) | 锁定版 Basic Memory 引擎交付与隐藏引擎管理 |
| [0018](docs/decisions/0018-deployment-owned-engine-sync.md) | 部署进程拥有的引擎同步与运维重试（草案） |

---

## 📝 版本记录

完整的新增、变更与修复清单见 [CHANGELOG.md](CHANGELOG.md)。当前线上一览：

### v0.0.4 — 2026-12-31（当前版本）

- **引擎随平台锁定交付、后台只读**：Basic Memory 锁定为 `1.1.0`，Docker 镜像内置只读引擎环境；
  后台旧安装 / 升级 / 取消接口退役（`410`），「引擎管理」入口收口，平台概览与共享引擎设置只读展示
  状态与恢复提示。引擎同步由部署进程启动时自动执行，失败后由部署人员通过一次性启动参数
  `MEMORA_ENGINE_RETRY_JOB_ID` 受控重试。见 [ADR-0017](docs/decisions/0017-pinned-engine-delivery.md) 与
  [ADR-0018](docs/decisions/0018-deployment-owned-engine-sync.md)。
- **知识引擎防腐层（E0–E4）**：领域端口与 Basic Memory 适配集中到 `application/ports/engine.py` 与
  `infrastructure/engines/basic_memory/`，检索结果二次校验授权归属；无新增数据库迁移与破坏性 API 变更。
  见 [ADR-0015](docs/decisions/0015-knowledge-engine-interface.md)。
- **项目服务拆分与目录缺失隔离**：`ProjectService` 拆分为归属证据、登记发布与同步重试服务；目录清单
  遍历改用显式栈并复检；登记读回失败 / 非法条目不再放行发布或启动；外部同步导致目录缺失时返回 `409`
  并隔离受影响项目，不自动重建。见 [ADR-0016](docs/decisions/0016-external-project-changes.md)。
- **品牌与文档**：新增 Memora 主图标、字标与 favicon，文档目录重组为 `功能文档` / `任务计划` / `decisions`。
- 仅发布平台 wheel（无桌面端）；升级方式为管理后台 → 平台升级 → 检查更新 → 升级。完整新增、变更、
  修复及已验证 / 未验证范围见 [CHANGELOG.md](CHANGELOG.md)。

### v0.0.3 — 2026-12-25

- **引擎候选环境与兼容预检**：候选版本安装在独立 venv 中，不移动、不改动当前活动环境；
  预检在临时沙箱里验证双用户五项目的配置、登记、检索、重建等能力，跨版本由旧版本真实创建
  临时 SQLite / PostgreSQL 库并核验重写结果。结果区分 `passed` / `failed` / `not_applicable` /
  `unverified`，未通过或未验证不会记录为已验证，候选环境会被清理。见 [ADR-0013](docs/decisions/0013-fresh-storage-layout.md)。
- **受控引擎切换与自动回滚**：切换任务持久化为「候选安装 → 能力验证 → 备份核验 → 停旧进程 →
  切换 → 业务复验 → 完成 / 自动恢复 / 维护阻断」；切换前生成并核验恢复点，业务复验失败会
  自动恢复旧版本、配置、数据库、项目文件和映射，无法完整恢复时进入维护阻断并给出恢复指引。
  PostgreSQL 部署暂不支持本地可验证数据库快照，有迁移风险的切换会被拒绝并保持原引擎。
- **管理员引擎管理界面**：展示活动环境、指针状态、候选版本、兼容预检记录、任务阶段、回滚与
  维护阻断/恢复指引；严格区分 PyPI 可安装列表与已验证列表，未实测组合标注「跨版本未验证」或「未验证」。
- **真实引擎验收**：完成 Basic Memory 1.0.0 → 1.1.0 的 isolated / shared 受控切换与失败回滚
  演练，并补齐真实 BM 1.1.0 在线重新关联与 blocked 隔离验收。

### v0.0.2 — 2026-12-23

- **更名为 Memora**：发行版、命令、包名、环境变量前缀统一为 `memora` / `MEMORA_`，同时保留
  `basic-memory-platform` 旧命令与 `BMP_` 旧变量、旧包名、旧数据目录，升级无需改脚本。
- **显式存储布局**：每个项目拥有显式、可校验的目录，拒绝符号链接 / 联接点 / 目录穿越 / 被替换的根目录；
  配置发布集中管理，遵循 Basic Memory 的 permalink 重写。见 [ADR-0013](docs/decisions/0013-fresh-storage-layout.md)。
- **持久化项目改名与目录迁移**：可只改显示名或同时移动目录，支持中断恢复；异常项目进入 `blocked`
  并被隔离。见 [ADR-0014](docs/decisions/0014-project-rename-relocation.md)。
- **异常项目不再拖累健康项目**：`blocked` 项目不再阻塞同引擎下其他项目的登记与检索。
- **只读存储视图**：新增 `GET /api/workspace/storage` 与前端「同步根目录」面板，只给相对路径、不启动引擎。
- 修复前端静态资源缓存导致旧界面滞留，及若干存储健壮性问题（见更新日志）。

### v0.0.1 — 2026-12-19（首个版本）

- 独立自托管的 Basic Memory 控制台：账号 / 套餐管理、工作区仪表盘、用户运行时隔离。
- 首次运行向导与共享引擎模式、自定义嵌入 API 端点。
- 管理员原地自升级（校验 SHA256、迁移、可回滚，保留最近三个版本）。
- Obsidian 风格工作区（Markdown、双链、知识图谱、笔记版本快照）。
- Agent 集成：私有项目隔离 + 鉴权 REST / MCP 工具 + 显式共享与跨项目检索。

---

## 📄 关于

Memora 是一个独立自托管的 Web 控制台，用于安装、配置与管理上游 [Basic Memory](https://github.com/basicmachines-co/basic-memory) 包。

- 问题反馈和功能建议：<https://github.com/Sustainedg/Memora/issues>
- 参与开发：见下方[开发者指南](#-开发者指南)和 [编码规范](docs/功能文档/coding-standards.md)
