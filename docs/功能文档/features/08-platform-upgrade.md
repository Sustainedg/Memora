# F-08 平台自升级与回滚

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
管理员通过浏览器完成 Memora 平台的检查更新、升级、回滚和原地重启。平台以单个 wheel 发布（内含已构建前端），升级只改数据目录中的运行代码，不重建镜像；失败保留原版本，可回滚到保留版本。

## 角色与前置条件
- 仅管理员可访问升级接口与页面；未登录 401、普通账号 403。
- 部署配置了发布仓库（默认 `Sustainedg/Memora`）、GitHub API/代理/令牌（如需）；服务器可下载 Release；已备份数据目录与平台数据库。
- 当前版本从活动发布目录旁的 `memora-*.dist-info` 读取，取不到回落到安装发行版元数据。

## 正常流程
1. **查看**：`GET /api/admin/update` 返回当前版本、已安装发布与活跃指针信息；`GET /api/admin/update/check` 读取 Release 最新版本比较（忽略末尾零，非数字段按零处理；本地开发版本不破坏流程）；检查失败返回 502。
2. **安装**：`POST /api/admin/update/install` → 后台任务：
   - 下载 Release 资产（`memora-<version>-py3-none-any.whl`）；
   - 校验 Release 正文 `sha256:` 摘要与体积；
   - 解压到 `releases/<版本>/`，拒绝越界路径、绝对路径与符号链接；
   - 校验内容（平台包、dist-info、元数据版本号）；
   - 在独立解释器中导入验证，导入路径必须落在发布目录内（防旧代码顶替）；
   - 用新代码执行数据库升级（`db upgrade`）；
   - 原子切换 `releases/current.json` 指针；
   - 原地重启进程（Linux 替换进程映像、PID 不变；Windows 子进程启动、旧进程退出并等待端口释放）。
3. **回滚**：`POST /api/admin/update/rollback` 将指针指回仍安装的旧版本并重启；服务器保留最近三个旧版本，另加当前正在运行版本。
4. **重启**：`POST /api/admin/update/restart` 只重启不改版本。
5. **任务查询**：`GET /api/admin/update/job` 返回任务状态，响应禁缓存；冲突返回 409。

## 业务规则与状态转换
- 单个 wheel 即完整版本；升级不依赖镜像重建；容器重建后仍运行管理员安装过的版本（数据目录随容器保留）。
- 任何一步失败都保留原版本指针，服务继续运行。
- 任务状态写入数据目录 `update.json`；重启后未完成任务标中断，不自动重放。
- 启动时只激活比当前安装版本更新的发布，重建的镜像不会被数据目录里更旧的发布降级。
- 同一时刻只允许一个升级任务；资源冲突 409。
- 子进程超时与回收：导入校验 120 秒、数据库升级 600 秒，超时结束子进程；输出最多保留 64 KB，超出丢弃；解压/清理/指针写入在线程中执行，不占用事件循环。
- 升级不改动镜像内安装副本；数据目录 `releases/` 可能含改名前旧版本，`releases.py` 按发布目录 dist-info 判断用 `memora` 还是 `basic_memory_platform` 入口，支持跨改名升级与回滚。
- 发布流程 `scripts/release.sh`：版本号唯一来源 `pyproject.toml`；tag 必须一致；工作区必须干净；构建前端并打 wheel；用 `gh` 创建/更新 Release 并在正文写 `sha256:`；`MEMORA_UPDATE_REPO/API/PROXY/TOKEN` 配置私有部署。

## 权限与异常行为
- 未登录 401、非管理员 403、任务冲突 409、检查更新失败 502。
- 下载摘要/体积不匹配、解压路径越界/符号链接、元数据版本不符、导入越界、迁移失败：任务失败，指针不切换，原版本继续运行。
- 任务中断/重启不自动重放；需管理员核对后重新提交。
- 不暴露仓库令牌、绝对发布路径或原始子进程输出给普通接口。

## 可验证验收标准
- 版本解析、摘要校验、解压防护、内容校验、指针切换、回滚、任务互斥、管理员路由均通过自动化（`tests/test_updates.py`）。
- 普通账号访问升级接口 403；未登录 401；并发提交 409。
- 模拟任一步骤失败时原版本仍运行、指针未切换；回滚后运行旧版本。
- 前端升级页正确展示加载/检查/任务进度/错误/回滚状态；断网/刷新/账号切换不产生错误状态。
- 明确未验证：真实 GitHub Release 下载、容器内 PID 1 替换、跨版本数据库迁移的真实环境验收（需发布环境补验）。

## 相关实现与验证
- 架构/决策：`../architecture.md` 第 6 节、[ADR-0011](../../decisions/0011-platform-self-upgrade.md)、[ADR-0012](../../decisions/0012-memora-rename.md)；运维：`../operations.md` 第 6 节。
- 代码：`application/updates.py`、`infrastructure/runtime/releases.py`、`api/updates.py`、`scripts/release.sh`。
- 测试：`tests/test_updates.py`、`frontend/tests/updates.test.ts`。
