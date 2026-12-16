<h1 align="center">🧠 Basic Memory Platform</h1>

<p align="center">独立自托管的 Web 控制台 —— 用于安装、配置与管理上游 Basic Memory 包。</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-blue" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-blue" alt="FastAPI 0.115+">
  <img src="https://img.shields.io/badge/version-0.1.0-blue" alt="版本 0.1.0">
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
├─ frontend/           # 前端界面（TypeScript / Vite）
├─ tests/              # 自动化测试
├─ Dockerfile
├─ compose.yaml
└─ pyproject.toml
```

---

## ✦ 功能速览

- **多工作区管理**：每个工作区拥有独立的配置目录、Markdown 笔记目录，以及（使用 PostgreSQL 时）由平台预置的数据库。
- **独立后端实例**：平台为每个活跃工作区启动一个仅监听本机回环地址的 Basic Memory API 进程，并通过需要认证的 `/api/memory/` 路由代理访问。
- **账号与权限**：全新平台上的首个账号获取管理员角色，之后注册的账号仅拥有工作区访问权。
- **管理员概览**：聚合展示注册用户数、工作区数、笔记数、存储占用、向量就绪度与 Basic Memory 版本；仅提供聚合计数，工作区笔记内容仅对其所有者可见。
- **仪表盘**：内置嵌入模型设置面板（FastEmbed 或 OpenAI 兼容 API）、实时供应商连通测试、笔记/存储/向量摘要，以及最多 5 条 Markdown 预览。
- **密钥保护**：API 密钥仅以已配置/未配置状态返回；留空密钥输入框会保留已存密钥，`clear_api_key` 字段可将其清除。

---

## ⚀ 快速开始

```powershell
$env:BMP_SECRET_KEY = (python -c "import secrets; print(secrets.token_urlsafe(48))")
python -m venv .venv
.venv\Scripts\pip install -e .
.venv\Scripts\basic-memory-platform
```

打开 <http://localhost:8787>，API 文档位于 `/docs`。

> ⚠ **远程访问提示**  
> 如需从远程访问，请先置于 HTTPS 与反向代理之后，再开放注册入口。

---

## ⛠ 配置项

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `BMP_SECRET_KEY` | **必填** | 随机长密钥，启动前必须设置。 |
| `BMP_DATA_DIR` | `./platform-data` | 数据库与用户数据的持久化存储目录。 |
| `BMP_DATABASE_URL` | SQLite 默认路径 | 部署级的数据库设置，同时用于平台元数据与 Basic Memory 后端；详见下文。 |
| `BMP_HOST` | `127.0.0.1` | 服务监听地址。 |
| `BMP_PORT` | `8787` | 服务监听端口。 |

---

## ⚙ 数据库与部署模式

`BMP_DATABASE_URL` 是面向整个部署的数据库配置，同时作用于平台元数据与 Basic Memory 后端：

- **SQLite（默认）**：保持默认值即可，每个账号使用独立的 SQLite 文件。
- **PostgreSQL**：设为 PostgreSQL 连接串后，平台会为每个账号在同一服务器上预置一个隔离的 PostgreSQL 数据库。所用 PostgreSQL 角色需要 `CREATEDB` 权限。

> 用户无法自行选择后端或连接串。

Basic Memory 仅在收到已认证的安装请求后，才会安装到平台管理的 `basic-memory-runtime` 虚拟环境中；升级同样复用该环境。

---

## ⚠ 账号与角色

- 全新平台上的**首个账号**会被赋予管理员角色，可以安装或升级共享的 Basic Memory 运行时。
- 之后注册的账号仅获得工作区访问权限。
- 请只运行**一个平台进程/副本**，以保证首个账号分配与包升级保持串行化。

---

## ◧ 工作区架构

- 每个工作区拥有私有配置与 Markdown 目录；若使用 PostgreSQL，则同时拥有平台预置的数据库。
- 平台为每个活跃工作区启动一个仅绑定回环地址的 Basic Memory API 进程，并通过需认证的 `/api/memory/` 路由代理其 API。
- `workspace` 关系是所有权边界；未来可演变为工作区成员模型，而无需向 Basic Memory 自有表添加租户字段。

---

## 🌐 安全与备份

- 设置一个足够长且随机的 `BMP_SECRET_KEY`。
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

仓库内附带 `Dockerfile` 与 `compose.yaml`，可直接使用 Docker Compose 构建并启动平台服务（默认映射 `127.0.0.1:8787`，数据位于命名卷 `platform-data`）。

```powershell
docker compose -f compose.yaml up --build
```

> 启动前请先在 `.env` 中设置 `BMP_SECRET_KEY`（可参考 `.env.example`）。
