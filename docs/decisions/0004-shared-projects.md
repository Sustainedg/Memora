# ADR-0004 独立共享项目与显式成员

取代 ADR-0001 第 6 条。用户在 POST /api/workspace/projects 指定 shared=true，创建无私有归属、无成员的 workspace_shared 项目。私有项目不可转换。GET /api/workspace/projects/{id}/members 返回版本与本工作区 Agent 权限。PUT 同路径追加 /{agent_id}，提交 version 和 access。none 撤销，read 允许发现和读取，write 增加创建与编辑，delete 再增加删除。只有用户能管理。禁用暂停访问，重新启用恢复未撤销授权。归档撤销所有成员，恢复后重新授权。

单实例下成员变更与写操作持有同一工作区锁直到提交，先获得锁的写可完成，撤销提交后新写重新查库。已授权读取允许完成。不缓存授权或共享内容。成员变更递增版本，拒绝旧版本覆盖。文件并发沿用 SHA-256。此版本仅提供单项目搜索，后续联合检索见 [ADR-0005](0005-agent-search.md)。

## 本次验证

根目录运行 `python scripts/check.py`，后端 54 项、前端 8 项通过，无跳过。临时 SQLite 验证 REST、真实 HTTP MCP、共享写冲突、撤权与归档恢复。临时 PostgreSQL 验证迁移和复合外键，Basic Memory 1.1.0 使用 SQLite 验证索引搜索与权限撤销。在途操作测试通过保持真实授权作用域验证撤销等待锁释放。未验证多实例、浏览器交互和 PostgreSQL 引擎索引。
