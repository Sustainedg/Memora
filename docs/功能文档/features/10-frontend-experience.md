# F-10 前端双空间、路由与任务恢复体验

> 文档基线：2026-12-25 v0.0.3 规格整理，迁入仓库于 2026-12-26。此处记录业务行为、约束和验收目标；细节应与当前代码、测试和[最新架构](../architecture.md)核对。知识引擎接口化由 [ADR-0015](../../decisions/0015-knowledge-engine-interface.md) 补充并优先于旧的底层实现描述；未执行的真实环境回归不得标为通过。本次迁移仅整理文档，未重新执行代码测试。

## 目标与范围
一个 Vue 工程、一个部署产物，提供个人知识空间 `/app` 与系统管理后台 `/admin` 两套布局与权限边界；覆盖路由守卫、深链接、笔记工作台、设置中心、管理端引擎/升级页面，以及长任务的加载/恢复/并发/账号切换语义。

## 角色与前置条件
- 个人空间：已登录的人类用户，管理本人 Workspace。
- 管理后台：仅管理员；`/admin` 与 `/admin/engine` 仅管理员可用。普通账号直接访问后台被重定向回工作台。
- 所有后端请求统一经过 `frontend/src/api/client.ts`；服务端返回 401 且对应当前令牌时通知登录失效（不能把权限不足误判为登录失效）。

## 路由结构（`navigation.ts` / `router.ts`）

```text
/                         → /app
/login                    → 登录页
/app                      → 个人空间布局
  /app/projects/:projectId/notes#file=<相对路径>   笔记工作台
  /app/projects/:projectId/graph                   全图
  /app/settings                                     设置中心
    /app/settings/projects（别名 /app/projects）    项目管理
    /app/settings/agents（别名 /app/agents）        我的 Agent
    /app/settings/credentials（别名 /app/credentials）访问凭据
    /app/settings/preferences                       工作区设置
    /app/settings/sync（别名 /app/sync）            同步
    /app/settings/space                             空间统计
/admin                    → 管理后台布局（仅管理员）
  /admin                                           平台概览
  /admin/engine/settings                           引擎设置
  /admin/engine                                    引擎管理
  /admin/update                                    平台升级
```

- 深链接 `/app/projects/:projectId/notes#file=相对路径`：片段不随页面请求发送，但出现在历史与复制链接中；链接不授予访问权。项目不可用时停止，不打开默认项目同名文件。
- 无会话访问深链接先登录，登录后回本人笔记工作台；直接访问后台只保留预定义登录目的地；已有会话刷新按 URL 恢复。
- 旧别名（projects/agents/credentials/sync）保留；组件卸载清除一次性凭据与请求。

## 页面职责
- **笔记工作台**：左栏项目切换/文件夹树，中间 Markdown 编辑，右栏知识图谱、反向链接、出站链接；`[[` 自动补全当前项目路径；`Ctrl/⌘+K` 搜索；未指定笔记时打开本标签上次成功读取且在账号/项目图谱中的笔记，否则列表第一项；进入设置中心前检查未保存编辑；退出清除暂存位置。
- **搜索**：默认当前项目 local；用户主动切跨项目并选择范围；关闭弹窗/切换账号/修改条件取消旧请求并清除旧结果；命中项按项目 ID + 路径跳转；指定项目不可用时停止。
- **设置中心**：个人资料（昵称/简介/头像裁剪 96×96 上传）、空间统计（活动项目、笔记、解析链接、未撤销凭据）、项目管理（改名/目录迁移提示、重新关联候选、同步根目录相对路径与状态）、Agent、访问凭据、工作区设置（模型/检索/索引/重排/同步等，枚举与范围来自后端）、引擎同步/向量任务。
- **管理后台**：平台概览（聚合统计不读正文）；引擎管理（活动环境/指针告警、候选版本、兼容记录与能力状态、任务阶段/失败/回滚/维护阻断与恢复指引）；平台升级（检查更新/升级/回滚/重启）。
- **初始化页** `/initialize` 与登录页；初始化任务状态由 `/api/bootstrap` 驱动。

## 状态与任务语义（重要）
- 认证完成后先展示应用框架；摘要、图谱、引擎、本地版本与外部版本列表各自处理加载与失败；下拉框绑定实际 value，默认项来自真实列表，加载/空列表显示占位并禁用提交。
- 长任务进度以服务端为准：提交带幂等请求号/防重复；刷新、切页、切换账号、轮询失败重连均须验证；轮询有超时、重试间隔、过期响应保护；退出登录停止并清空；网络错误不等于任务失败或成功。
- 切换项目/账号时清空旧视图与暂存结果，按请求代次丢弃迟到响应（同项目连续打开笔记共用请求代次）；A→B→A 不串数据。
- 目录迁移/重新关联表单：显示当前名与完成后名称、迁移影响提示（单库同步路径、目标占用、大小写临时名、共享引擎短暂停用）；错误重试复用同一 `request_id`；候选过期/冲突清空旧候选允许重查；账号切换或卸载中止请求并丢弃迟到响应。
- 引擎管理页：维护中禁用提交；加载/空/轮询错误处理正确；严格区分 PyPI 可安装列表与已验证列表。
- 安全渲染：Markdown 经 marked 解析 + DOMPurify 清洗；不拼接用户 HTML；`markdown.ts` 管理；链接通过 DOM API 构造。

## 权限与异常行为
- 前端不决定权限；页面隐藏按钮不是安全控制，每个后端请求仍需服务端授权。
- 管理员入口不向普通用户显示；但即使直接访问 URL，路由守卫与后端接口仍校验并拒绝。
- 401 才触发登录失效；403 显示无权限；404 不打开默认项目替代；错误提示不暴露绝对路径/密钥/其他项目信息。
- 单个页面/请求失败不导致整个应用不可用；核心框架先展示。

## 可验证验收标准
- 普通用户访问 `/admin` 被重定向/拒绝；管理员可进入；刷新深链接保持位置；无会话访问深链接登录后回工作台。
- 慢响应/失败切换/A→B→A 不显示旧项目内容；账号切换清空旧状态与迟到响应。
- 安装/升级/索引/引擎任务：提交后刷新恢复、重复提交不重跑、断网不误判、退出登录停止轮询。
- 笔记未保存进入设置中心被提示；旧版本确认保存才覆盖；搜索跨项目结果点击跳转正确项目。
- 前端测试覆盖：workspace、agents、membership、search、storage、installation、engine、vectorJob、updates、initialization 等（`frontend/tests/`）；`pnpm lint/format:check/test/build` 通过。

## 相关实现与验证
- 架构/决策：`../architecture.md` 第 1 节、[ADR-0006](../../decisions/0006-frontend-spaces.md)、[ADR-0011](../../decisions/0011-platform-self-upgrade.md)、[ADR-0014](../../decisions/0014-project-rename-relocation.md)。
- 代码：`frontend/src/router.ts`、`navigation.ts`、`api/client.ts`、`workspace/*`、`admin/*`、`state.ts`、`installation.ts`、`vectorJob.ts`、`engineStatus.ts`、`markdown.ts`、`search.ts`。
- 测试：`frontend/tests/*.test.ts`、`tests/test_frontend.py`。
