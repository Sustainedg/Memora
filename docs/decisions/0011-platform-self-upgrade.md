# ADR-0011 平台后台原地升级

平台自身以 wheel 发布，一个 wheel 内含已构建的前端，因此单个文件就是一个完整的平台版本。管理员在系统管理后台「平台升级」页检查更新并安装：新版本从 GitHub Releases 下载，按 Release 正文的 `sha256:` 行校验摘要，解压到数据目录的 `releases/<版本>/`，校验内容后用新代码执行 `db upgrade`，最后切换指针并原地重启。

活跃版本记录在数据目录的 `releases/current.json`。Coda 用 `current` 符号链接表达同一件事，但 Windows 的符号链接不可靠，因此改用可移植的 JSON 指针文件。

升级流程不改动镜像内的安装副本：进程重启时用新代码替换运行中的进程映像，进程号不变（容器仍是 PID 1，服务管理器继续看同一个进程）。Windows 没有 execve，替换进程作为子进程启动，旧进程退出，子进程等待端口释放后再监听。

回滚把指针指回仍然安装的旧版本目录并重启。旧版本保留最近三份，另加当前正在运行的一份。

## 实施和验收

- 升级接口仅管理员可用：未登录返回 401，普通账号返回 403。接口为 GET /api/admin/update、GET /api/admin/update/check、GET /api/admin/update/job、POST /api/admin/update/install、POST /api/admin/update/rollback、POST /api/admin/update/restart。任务冲突返回 409，检查失败返回 502。
- 下载必须通过摘要与体积校验，解压拒绝越界路径、绝对路径和符号链接。校验内容包含平台包、dist-info 及元数据版本号。新版本在独立解释器中导入，导入路径必须落在发布目录内，防止旧代码顶替。
- 版本比较忽略末尾零，非数字段按零处理，本地开发版本不会破坏升级流程。启动时只激活比当前安装版本更新的发布，重建的镜像不会被数据目录里更旧的发布降级。
- 运行版本取自包旁边的元数据：原地升级后代码来自发布目录，镜像里安装的旧发行版不再是当前版本，因此以后台目录下的 `basic_memory_platform-*.dist-info` 为准，取不到时回落到发行版元数据。
- 任务状态写入数据目录的 update.json，重启后未完成的任务标记为中断，不会自动重放。指针切换前完成下载、校验、导入验证和数据库迁移，任何一步失败都保留原指针。
- 子进程有超时和回收路径：导入校验 120 秒、数据库升级 600 秒，超时后结束子进程；子进程输出最多保留 64 KB，超出部分丢弃。解压、清理和指针写入都在线程中执行，不占用事件循环。
- 离线验证：`python -m unittest discover -s tests -p test_updates.py`，覆盖版本解析、摘要校验、解压防护、指针切换、回滚、任务互斥与管理员路由。未在本次验收中验证真实 GitHub Release 下载、容器内 PID 1 替换和跨版本数据库迁移。
- 发布流程见 `scripts/release.sh`：版本号取自 pyproject.toml，工作区必须干净，构建前端并打 wheel，Release 正文写入 `sha256:` 行。私有部署用 `BMP_UPDATE_REPO` 指向自己的仓库，`BMP_UPDATE_GITHUB_API` 指向 GitHub Enterprise，`BMP_UPDATE_PROXY` 指向代理，`BMP_UPDATE_GITHUB_TOKEN` 提供访问令牌。
