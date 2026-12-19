# ADR-0002 单实例平台的引擎安装任务

已采用。引擎环境由所有工作区共用，单实例平台在 FastAPI lifespan 内持有一个安装服务。

- 管理员提交 POST /api/installation/install 或 /upgrade，可选 version 查询参数。返回值改为 202 和包含 id 的任务对象。已有未结束任务时返回 409。旧客户端需要同步更新。
- 已认证用户可通过 GET /api/installation/job 获取当前或最近一次任务。首次为 null。前端运行中每秒轮询，断线后重试。最近 12 条事件和任务结果均不含原始 pip 输出。
- 开始和结束时原子写入 MEMORA_DATA_DIR/installation.json。执行中事件保留在服务进程内。浏览器刷新重新查询，平台重启将残留的 running 标为 interrupted。当前没有断点续装、自动重试或自动回滚。
- GET /api/installation/local 读取本地环境的 dist-info。GET /api/installation 另查 PyPI，按版本顺序提供最近 30 个未撤回的稳定发行版。发布列表不能保证每个版本均兼容当前 Python 与现有索引。
- 版本检查失败不停止运行时。安装期间工作区运行时请求快速报告不可用，本地 Markdown 读写和图谱仍可用。切换安装版本后按需启动工作区进程。
- 本方案依赖单进程排他执行。多副本部署前需要跨进程互斥、任务归属和进程恢复机制。
