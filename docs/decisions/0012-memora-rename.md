# ADR-0012 平台更名为 Memora

平台原名为 Basic Memory Platform（`basic-memory-platform`），与上游引擎 Basic Memory 名称相近，容易把管理平台和知识引擎当成同一个产品。现在平台统一叫 Memora：发行包 `memora`、命令 `memora`、Python 包 `memora`、环境变量前缀 `MEMORA_`、默认数据目录 `/var/lib/memora`。上游引擎保持自己的名称——`basic_memory` 模块、`basic_memory-*.dist-info`、`BASIC_MEMORY_*` 变量和引擎数据库都来自上游，不属于改名范围，Dockerfile 中的引擎安装流程也不因此改变。

改名必须对已经在运行的安装无感：旧部署的 `.env`、compose 文件、升级脚本和升级中的自替换流程都在使用旧名字。因此保留一层明确的兼容，而不是要求管理员同时改完所有东西。

## 实施的兼容范围

- 命令：wheel 同时注册 `memora` 与 `basic-memory-platform` 两个入口，后者转发到 `memora.cli:main`。
- 环境变量：`memora.infrastructure.environment.get()` 先读 `MEMORA_`，缺失时再读 `BMP_`；向子进程写入时两个前缀同时设置，回滚到改名前发布的版本仍能读到配置。除该模块外，不再有代码直接读 `os.getenv`。
- Python 包：`compat/basic_memory_platform` 随 wheel 发布，`import basic_memory_platform` 和 `python -m basic_memory_platform.cli` 仍可用。平台内部代码与测试只引用 `memora`。
- 数据目录与卷：compose 的服务环境变量和卷挂载改为 `/var/lib/memora`，命名卷仍叫 `platform-data`，已有数据不会新建空目录。单机部署若新目录不存在、旧目录 `/var/lib/basic-memory-platform` 已有安装，则继续使用旧目录。
- 原地升级：数据目录 `releases/<版本>/` 里可能还留着改名前发布的版本。`releases.py` 按发布目录内的 dist-info 判断该版本用 `memora` 还是 `basic_memory_platform` 导入和执行，回滚到旧版本、以及旧版本交接到新版本都能找到入口。

## 实施和验收

- 兼容层在下一轮大版本移除：移除时删除 `compat/basic_memory_platform`、`[project.scripts]` 的旧入口、`environment.py` 的 `BMP_` 回退和 `deployment.py` 的旧数据目录回退，并在 README 与升级说明中写明。
- 新代码不得新增旧名称引用。README「从旧版本升级」一节、`.env.example` 末尾注释和本 ADR 是仅有的对外说明。
- 打包验证：构建 wheel 后检查顶层同时有 `memora/`、`basic_memory_platform/` 和 `memora-0.1.0.dist-info/`，`entry_points.txt` 含两个命令；在空虚拟环境执行 `pip install -e ".[dev]"` 后两个包都能导入、两个命令都能运行 `--help`。
- 回归：`python scripts/check.py` 通过；兼容目录纳入 Ruff 的检查路径，`tests/test_architecture.py` 仍保证分层依赖方向不变。
- 未在本 ADR 中验证：真实 Docker 镜像构建和旧卷上的容器升级，需要发布环境内的真实引擎下载。
