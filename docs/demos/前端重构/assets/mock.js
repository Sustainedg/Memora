/* Memora 前端重构 · 10 方案共享的演示数据（纯前端 Mock，不请求真实后端） */
(function () {
  const NOTES = [
    {
      id: 'graph', title: '知识图谱设计笔记', path: '设计/知识图谱设计笔记.md',
      tags: ['设计', '图谱'], updated: '今天 14:20', words: 842, tone: '#3f7a57',
      excerpt: '把笔记当作节点，让链接自己长出脉络。图谱不是装饰，而是检索之外的第二条入口。',
      content: `# 知识图谱设计笔记\n\n图谱的职责不是“好看”，而是把散落的笔记变回一张可以**走**的地图。\n\n## 三个决定\n\n- **节点来自文件树与 Frontmatter**，不另建索引表。\n- **连边只认真实的 [[wikilink]]**，未解析的链接显示为虚线下划。\n- **图谱与列表共享一次数据请求**，切换视图时不重新抓取。\n\n## 待验证\n\n- 超过 200 个节点时的力导向性能（当前 128 个，掉帧不明显）。\n- 是否要给孤立节点加淡色描边。\n\n> 关联：[[链接语法约定]] · [[嵌入模型选型记录]]`
    },
    {
      id: 'links', title: '链接语法约定', path: '规范/链接语法约定.md',
      tags: ['规范', '图谱'], updated: '昨天 19:05', words: 318, tone: '#6c8a3a',
      excerpt: '方括双层链接、井号锚点、竖线别名——把约定写死，解析器才不猜。',
      content: `# 链接语法约定\n\n平台内统一使用方括双层语法 \`[[目标]]\`，目标可以是笔记标题，也可以是相对路径。\n\n## 写法\n\n- \`[[知识图谱设计笔记]]\` —— 按标题解析。\n- \`[[设计/知识图谱设计笔记.md]]\` —— 按路径解析。\n- \`[[知识图谱设计笔记|图谱笔记]]\` —— 竖线后为显示别名。\n\n## 解析顺序\n\n1. 路径精确匹配。\n2. 标题忽略大小写匹配。\n3. 都不中则渲染为虚线下划的“未解析”状态，不报错。\n\n> 回到：[[知识图谱设计笔记]]`
    },
    {
      id: 'embed', title: '嵌入模型选型记录', path: '工程/嵌入模型选型记录.md',
      tags: ['工程', '向量'], updated: '12 月 14 日', words: 1260, tone: '#3a6c8a',
      excerpt: 'FastEmbed 本地模型负责离线兜底，OpenAI 兼容接口留给想用大厂的用户。',
      content: `# 嵌入模型选型记录\n\n## 结论\n\n默认走 **FastEmbed 本地模型**（BAAI/bge-small-en-v1.5，384 维），设置里可一键切到 **OpenAI 兼容接口**。\n\n## 为什么\n\n- 本地模型免密钥、零外呼，首次索引约 96 条/分钟。\n- 兼容接口可填自定义地址与维度，但需显式测试连通。\n- 维度与模型名必须在写进配置前校验，避免半途索引失败。\n\n## 密钥处理\n\nAPI Key 只回**已配置 / 未配置**两种状态；留空即保留旧键，勾选“清除”才会删除。\n\n> 关联：[[检索策略：hybrid 还是向量]] · [[知识图谱设计笔记]]`
    },
    {
      id: 'hybrid', title: '检索策略：hybrid 还是向量', path: '工程/检索策略：hybrid 还是向量.md',
      tags: ['工程', '检索'], updated: '12 月 13 日', words: 976, tone: '#8a6c3a',
      excerpt: '全文搜索准、向量搜索宽，hybrid 把两者按相似度配比，再交给重排序收敛。',
      content: `# 检索策略：hybrid 还是向量\n\n## 三档模式\n\n- **text**：纯全文，快，适合短词精确命中。\n- **vector**：语义近邻，适合“我记得写过但想不起词”。\n- **hybrid**：默认。先召回，再重排序。\n\n## 参数经验值\n\n- 返回结果数 \`12\`、最低相似度 \`0.25\`。\n- 重排序候选 \`24\` 条时效果与耗时的平衡最好。\n\n> 关联：[[嵌入模型选型记录]] · [[知识图谱设计笔记]]`
    },
    {
      id: 'deploy', title: '自托管部署清单', path: '运维/自托管部署清单.md',
      tags: ['运维', '部署'], updated: '12 月 12 日', words: 1102, tone: '#5a5f8a',
      excerpt: '一份部署级数据库、一个平台进程、每个活跃工作区一个回环后端。',
      content: `# 自托管部署清单\n\n## 启动前\n\n- 生成随机长密钥 \`MEMORA_SECRET_KEY\`，只进环境变量。\n- 定好持久化目录 \`MEMORA_DATA_DIR\`，挂卷。\n- 选数据库：SQLite 默认；PostgreSQL 需角色有 CREATEDB。\n\n## 上去之后\n\n- 首个注册账号自动成为管理员。\n- 只跑一个平台进程/副本，保证首个账号与包升级串行化。\n- 远程访问请置于 HTTPS 与反向代理之后。\n\n> 关联：[[工作区权限模型]]`
    },
    {
      id: 'reading', title: '读书笔记：知识的边界', path: '阅读/读书笔记：知识的边界.md',
      tags: ['阅读'], updated: '12 月 11 日', words: 1540, tone: '#8a4a4a',
      excerpt: '记录的价值不在存了多少，而在被想起的那一刻能不能被找到。',
      content: `# 读书笔记：知识的边界\n\n真正稀缺的不是信息，而是**在需要时能把信息带到眼前**的那条路径。\n\n## 两句划线\n\n> 记忆是一张网，不是一只桶。\n\n> 你记下的每一句话，都在悄悄选择你未来能想到什么。\n\n## 落到工具\n\n- 少建文件夹，多写链接。\n- 每条链接都是一次“未来的我，请从这里进来”。\n\n> 关联：[[2026 年度关键词]]`
    },
    {
      id: 'inbox', title: '收件箱：散落的灵感', path: '收件箱/收件箱：散落的灵感.md',
      tags: ['收件箱'], updated: '今天 09:12', words: 264, tone: '#7a6c9a',
      excerpt: '图谱边上的悬停交互？给未解析链接加一键补全？还是先把 200 节点测完。',
      content: `# 收件箱：散落的灵感\n\n- 图谱节点悬停时，把相连的三篇笔记摘要浮出来。\n- 未解析的 wikilink 给一个“一键新建”的小按钮。\n- 设置面板里把“高级 JSON”收进最底部，默认不展开。\n- 移动端先只保留三件事：搜索、读、记。\n\n> 关联：[[知识图谱设计笔记]] · [[每周回顾 · 第 50 周]]`
    },
    {
      id: 'permissions', title: '工作区权限模型', path: '平台/工作区权限模型.md',
      tags: ['平台', '设计'], updated: '12 月 10 日', words: 735, tone: '#4a7a7a',
      excerpt: 'workspace 关系就是所有权边界，未来加成员模型也不必往笔记表塞租户字段。',
      content: `# 工作区权限模型\n\n## 现状\n\n- 每个账号一个私有工作区：独立配置、独立笔记目录、独立数据库文件。\n- \`workspace\` 关系是所有权边界。\n- 管理员只看到**聚合计数**，看不到他人笔记正文。\n\n## 演化方向\n\n成员模型留给工作区关系表；Basic Memory 自有表不添加租户字段。\n\n> 关联：[[链接语法约定]] · [[自托管部署清单]]`
    },
    {
      id: 'weekly', title: '每周回顾 · 第 50 周', path: '日志/每周回顾 · 第 50 周.md',
      tags: ['日志'], updated: '12 月 14 日', words: 590, tone: '#8a7a3a',
      excerpt: '这周写了 6 篇，修了 2 个前端 bug，把知识图谱的力导向从重画改成增量更新。',
      content: `# 每周回顾 · 第 50 周\n\n## 这周做了什么\n\n- 知识图谱改力导向，拖拽节点不再全量重排。\n- 设置面板拆分“索引与检索 / 写入 / 高级”。\n- 收件箱清掉 4 条：2 条转成笔记，2 条删掉。\n\n## 下周\n\n- 把 [[收件箱：散落的灵感]] 清空。\n- 给 [[2026 年度关键词]] 起个稿。`
    },
    {
      id: 'year', title: '2026 年度关键词', path: '日志/2026 年度关键词.md',
      tags: ['日志', '思考'], updated: '12 月 08 日', words: 412, tone: '#6a6a6a',
      excerpt: '自托管、慢记、图谱——三个词刚好能概括这一年。',
      content: `# 2026 年度关键词\n\n**自托管**：数据放在自己手里，才谈得上长期。\n\n**慢记**：少写一点，写深一点，链接多一点。\n\n**图谱**：把笔记从列表里解放出来，让它们互相找到。\n\n> 关联：[[读书笔记：知识的边界]] · [[每周回顾 · 第 50 周]]`
    }
  ];

  window.MEMORA = {
    user: { email: 'lin@example.com', name: '林知遥', role: '管理员', is_admin: true },
    metrics: {
      notes: 128, storage: '24.6 MB', vectorsReady: 96, vectorsTotal: 128,
      runtime: '运行中', version: '0.11.2', users: 4, workspaces: 4,
      allNotes: 312, allStorage: '61.2 MB', vectorPct: 92
    },
    notes: NOTES,
    edges: [
      ['graph', 'links'], ['graph', 'embed'], ['graph', 'hybrid'], ['links', 'permissions'],
      ['embed', 'hybrid'], ['deploy', 'permissions'], ['inbox', 'graph'], ['reading', 'year'],
      ['weekly', 'year'], ['inbox', 'weekly'], ['hybrid', 'embed'], ['year', 'reading']
    ],
    settings: {
      provider: 'FastEmbed 本地模型', model: 'BAAI/bge-small-en-v1.5', apiBase: '',
      dimensions: 768, apiKeySaved: true, searchType: 'hybrid', vectorK: 12,
      minSimilarity: 0.25, indexBatch: 64, embedBatch: 32, concurrency: 4,
      timeout: 30, syncBatch: 128, indexChanges: true, reranker: true,
      rerankerModel: 'bge-rerank-v2', rerankerCandidates: 24, env: 'user',
      logLevel: 'INFO', readOnly: false, kebab: true
    },
    installation: {
      installed: true, version: '0.11.2', latest: '0.11.2',
      runtime: 'basic-memory-runtime', updated: '2026-12-14 10:32'
    },
    activity: [
      { time: '14:20', text: '更新了《知识图谱设计笔记》', tone: '#3f7a57' },
      { time: '11:45', text: '向量索引同步完成 · 96 / 128', tone: '#3a6c8a' },
      { time: '09:12', text: '收件箱新增 2 条灵感', tone: '#7a6c9a' },
      { time: '昨天', text: '新建《链接语法约定》并加上双链', tone: '#6c8a3a' },
      { time: '昨天', text: '设置了嵌入模型：BAAI/bge-small-en-v1.5', tone: '#8a6c3a' }
    ]
  };

  /* 极简 Markdown 渲染器：只支持演示用到的几种块 */
  function esc(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }
  function inline(s) {
    return s
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\[\[([^\]|]+)(?:\|([^\]]*))?\]\]/g, function (_, target, alias) {
        var label = alias || target.split('/').pop().replace(/\.md$/, '');
        return '<a class="wikilink" href="#" data-wiki="' + target + '">' + label + '</a>';
      });
  }
  window.MEMORA.md = function (text) {
    var lines = text.split('\n'), html = '', listTag = null, quote = false;
    function close() {
      if (listTag) { html += '</' + listTag + '>'; listTag = null; }
      if (quote) { html += '</blockquote>'; quote = false; }
    }
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (/^\s*$/.test(line)) { close(); continue; }
      if (/^### /.test(line)) { close(); html += '<h3>' + inline(esc(line.slice(4))) + '</h3>'; continue; }
      if (/^## /.test(line)) { close(); html += '<h2>' + inline(esc(line.slice(3))) + '</h2>'; continue; }
      if (/^# /.test(line)) { close(); html += '<h1>' + inline(esc(line.slice(2))) + '</h1>'; continue; }
      if (/^&gt; /.test(esc(line))) { close(); quote = true; html += '<blockquote>' + inline(esc(line.slice(2))); continue; }
      if (/^- /.test(line)) {
        if (quote) { html += '</blockquote>'; quote = false; }
        if (listTag !== 'ul') { if (listTag) close(); html += '<ul>'; listTag = 'ul'; }
        html += '<li>' + inline(esc(line.slice(2))) + '</li>';
        continue;
      }
      if (/^\d+\. /.test(line)) {
        if (quote) { html += '</blockquote>'; quote = false; }
        if (listTag !== 'ol') { if (listTag) close(); html += '<ol>'; listTag = 'ol'; }
        html += '<li>' + inline(esc(line.replace(/^\d+\. /, ''))) + '</li>';
        continue;
      }
      close();
      html += '<p>' + inline(esc(line)) + '</p>';
    }
    close();
    return html;
  };
})();
