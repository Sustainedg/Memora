import * as d3 from 'd3';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import { api } from './api/client';
import type { DashboardSummary, EmbeddingSettings, Graph, GraphNode, Project, WorkspaceSettings } from './api/contracts';
import './style.css';

const app = document.querySelector<HTMLDivElement>('#app')!;
let token = sessionStorage.getItem('token') || '';
let currentUserId = sessionStorage.getItem('userId') || '';
let selectedNotePath:string|null=null;
let selectedNoteHash:string|null=null;
let graphNodes:GraphNode[]=[];
let activeProjectId='';
let availableProjects:Project[]=[];
let workspaceGeneration=0;
let workspaceAbort=new AbortController();

function isStale(generation:number, signal:AbortSignal):boolean{return generation!==workspaceGeneration||signal.aborted}
function reportError(error:unknown, generation:number=workspaceGeneration){if(generation==workspaceGeneration)toast(String(error))}

function shell(){app.innerHTML=`<aside><div class="brand">◈ <b>Memory</b><small>PLATFORM</small></div><nav><button class="active">⌘　知识空间</button><button id="settingsNav">⚙　空间设置</button><button id="adminNav" hidden>▣　平台管理</button></nav><div class="user" id="userLabel"></div></aside><main class="dashboard"><header><div><small>WORKSPACE / PERSONAL</small><h1>知识空间</h1></div><button id="logout" class="quiet">退出</button></header><section class="metrics"><div><small>笔记</small><strong id="noteCount">—</strong></div><div><small>磁盘占用</small><strong id="storage">—</strong></div><div><small>向量索引</small><strong id="vectors">—</strong></div><div><small>运行状态</small><strong id="runtime">—</strong></div></section><section class="workspace"><div class="graph-panel"><div class="panel-head"><div><h2>知识图谱</h2><small>探索笔记之间的双向链接</small></div><button id="refresh" class="quiet">↻　刷新</button></div><div class="graph-wrap" id="graph"><div class="empty">登录后加载知识图谱</div></div><div class="legend"><i></i> 笔记节点　 ·　点击节点查看内容　 ·　滚轮缩放</div></div><div class="notes-panel"><div class="panel-head"><div><h2>笔记浏览</h2><small id="noteHint">选择图谱节点查看笔记</small></div><button id="newNote" class="primary compact">＋ 新建</button></div><label class="note-search"><span>⌕</span><input id="noteSearch" type="search" placeholder="搜索笔记标题或路径"></label><div id="noteList" class="note-list"></div><div id="noteActions" class="note-actions" hidden><button id="editNote" class="quiet compact">编辑</button></div><article id="noteView" class="markdown"><div class="empty">选择一篇笔记开始阅读</div></article></div></section><section id="settingsPanel" class="overlay-panel" hidden><div class="panel-head"><div><h2>工作区设置</h2><small>配置 Basic Memory 的索引与搜索行为</small></div><button id="closeSettings" class="quiet">关闭</button></div><label>服务商<select id="provider"><option value="fastembed">FastEmbed 本地模型</option><option value="openai">OpenAI 兼容 API</option></select></label><label>模型<input id="model" placeholder="BAAI/bge-small-en-v1.5"></label><label>API 地址<input id="apiBase"></label><label>向量维度<input id="dimensions" type="number"></label><label>API Key<input id="apiKey" type="password"></label><label class="check"><input id="clearApiKey" type="checkbox"> 清除已保存的 API Key</label><details open><summary>索引与检索</summary><div class="form-grid"><label>搜索类型<select id="defaultSearch"><option>hybrid</option><option>text</option><option>vector</option></select></label><label>返回结果数<input id="vectorK" type="number" min="1" max="1000"></label><label>最低相似度<input id="minSimilarity" type="number" min="0" max="1" step="0.05"></label><label>索引批次大小<input id="indexBatch" type="number" min="1" max="10000"></label></div><div class="form-grid"><label>嵌入批次大小<input id="embeddingBatch" type="number"></label><label>嵌入并发数<input id="embeddingConcurrency" type="number"></label><label>请求超时（秒）<input id="embeddingTimeout" type="number"></label><label>同步批次大小<input id="syncBatch" type="number"></label></div><label class="check"><input id="indexChanges" type="checkbox"> 自动索引文件变更</label><label class="check"><input id="rerankerEnabled" type="checkbox"> 启用结果重排序</label><div class="form-grid"><label>重排序模型<input id="rerankerModel"></label><label>重排序服务商<select id="rerankerProvider"><option>fastembed</option><option>openai</option><option>litellm</option></select></label><label>候选文档数<input id="rerankerCandidates" type="number"></label></div></details><details><summary>高级参数（JSON）</summary><p class="settings-help">可编辑完整的工作区参数集合。平台保留数据库连接、路径与密钥字段。</p><textarea id="advancedConfig" spellcheck="false" aria-label="高级参数 JSON"></textarea></details><details><summary>运行与写入</summary><div class="form-grid"><label>运行环境<select id="env"><option>dev</option><option>user</option><option>test</option></select></label><label>日志级别<select id="logLevel"><option>TRACE</option><option>DEBUG</option><option>INFO</option><option>WARNING</option><option>ERROR</option></select></label><label>日期格式<select id="dateOrder"><option>YMD</option><option>MDY</option><option>DMY</option></select></label><label>CLI 输出<select id="cliStyle"><option>rich</option><option>plain</option></select></label></div><label class="check"><input id="readOnly" type="checkbox"> 只读模式</label><label class="check"><input id="frontmatter" type="checkbox"> 同步时确保 Frontmatter</label><label class="check"><input id="kebab" type="checkbox"> 新笔记文件名使用 kebab-case</label></details><div class="drawer-actions"><button id="testEmbedding" class="quiet">测试嵌入连接</button><button id="saveEmbedding" class="primary">保存全部设置</button></div></section><section id="adminPanel" class="overlay-panel" hidden><div class="panel-head"><div><h2>平台管理</h2><small>管理 Basic Memory 共享运行时</small></div><button id="closeAdmin" class="quiet">关闭</button></div><button id="checkInstall" class="quiet">检查版本</button><button id="installMemory" class="primary">安装 Basic Memory</button><button id="upgradeMemory" class="quiet">升级</button><pre id="adminOutput"></pre></section><div id="toast"></div></main>`;}
function installProjectControls(){
  const header=document.querySelector('header')!;
  const controls=document.createElement('div');
  controls.className='project-toolbar';
  controls.innerHTML='<label>项目<select id="projectSelect" aria-label="当前项目"></select></label><button id="setDefaultProject" class="quiet compact">设为默认</button><button id="createProject" class="primary compact">＋ 新建项目</button><button id="deleteProject" class="quiet compact">删除项目</button><button id="restoreProject" class="quiet compact">恢复项目</button>';
  header.after(controls);
}
function projectNotesUrl(projectId:string,path?:string){const base=`/api/workspace/projects/${encodeURIComponent(projectId)}/notes`;return path?`${base}/${path.split('/').map(encodeURIComponent).join('/')}`:base}
function authView(mode:'login'|'register'='login'){
  const registering=mode==='register';
  app.innerHTML=`<main class="auth-page"><div class="auth-art"><div class="brand light">◈ <b>Basic Memory</b></div><div class="art-copy"><span class="eyebrow">YOUR PERSONAL KNOWLEDGE SPACE</span><h1>让想法彼此<br>建立连接。</h1><p>集中管理你的笔记、配置与知识网络。</p><div class="orbit"><i></i><i></i><i></i><i></i><b>◈</b></div></div><small class="art-foot">LOCAL FIRST · YOUR DATA STAYS YOURS</small></div><section class="auth-card"><div class="auth-mobile brand">◈ <b>Basic Memory</b></div><span class="eyebrow">WELCOME TO YOUR WORKSPACE</span><h2>${registering?'创建你的账户':'欢迎回来'}</h2><p class="auth-sub">${registering?'注册后即可获得独立的知识工作区。':'登录以继续管理你的知识空间。'}</p><div class="auth-tabs"><button id="tabLogin" class="${registering?'':'selected'}">登录</button><button id="tabRegister" class="${registering?'selected':''}">创建账户</button></div><form id="authForm"><label>邮箱地址<input id="email" type="email" autocomplete="email" placeholder="you@example.com" required></label><label>密码<input id="password" type="password" autocomplete="${registering?'new-password':'current-password'}" placeholder="${registering?'至少 12 个字符':'请输入密码'}" minlength="${registering?'12':'1'}" required></label>${registering?'<label>确认密码<input id="confirmPassword" type="password" autocomplete="new-password" placeholder="再次输入密码" required></label>':''}<button id="submitAuth" class="primary auth-submit" type="submit">${registering?'创建账户':'登录'} <span>→</span></button><p id="authError" class="error" role="alert"></p></form><small class="auth-note">工作区数据相互隔离，凭据使用安全哈希存储。</small></section></main>`;
  document.querySelector('#tabLogin')!.addEventListener('click',()=>authView('login'));
  document.querySelector('#tabRegister')!.addEventListener('click',()=>authView('register'));
  document.querySelector('#authForm')!.addEventListener('submit',async event=>{event.preventDefault();const password=(document.querySelector('#password') as HTMLInputElement).value;if(registering&&password!==(document.querySelector('#confirmPassword') as HTMLInputElement).value){document.querySelector('#authError')!.textContent='两次输入的密码不一致';return}const submit=document.querySelector<HTMLButtonElement>('#submitAuth')!;submit.disabled=true;submit.textContent=registering?'正在创建…':'正在登录…';try{const data=await api<{access_token:string}>(`/api/${registering?'register':'login'}`,{method:'POST',body:JSON.stringify({email:(document.querySelector('#email') as HTMLInputElement).value,password})});token=data.access_token;sessionStorage.setItem('token',token);await start()}catch(e){document.querySelector('#authError')!.textContent=String(e);submit.disabled=false;submit.innerHTML=`${registering?'创建账户':'登录'} <span>→</span>`}});
}
function drawGraph(graph:Graph){
  const host=document.querySelector('#graph')!;host.replaceChildren();
  if(!graph.nodes.length){host.innerHTML='<div class="empty">还没有 Markdown 笔记。将笔记放入工作区后刷新。</div>';return}
  const width=host.clientWidth,height=Math.max(430,host.clientHeight);
  const svg=d3.select(host).append('svg').attr('viewBox',[0,0,width,height]);
  const root=svg.append('g');
  svg.call(d3.zoom<SVGSVGElement,unknown>().scaleExtent([.25,4]).on('zoom',event=>root.attr('transform',event.transform)));
  const links: d3.SimulationLinkDatum<GraphNode>[] = graph.edges.map(edge=>({...edge}));
  const simulation=d3.forceSimulation<GraphNode>(graph.nodes)
    .force('link',d3.forceLink<GraphNode,d3.SimulationLinkDatum<GraphNode>>(links).id(node=>node.id).distance(105))
    .force('charge',d3.forceManyBody<GraphNode>().strength(-250))
    .force('center',d3.forceCenter(width/2,height/2))
    .force('collide',d3.forceCollide<GraphNode>(26));
  const link=root.append('g').selectAll<SVGLineElement,d3.SimulationLinkDatum<GraphNode>>('line').data(links).join('line')
    .attr('stroke','#c9c5ba').attr('stroke-opacity',.8).attr('stroke-width',1.4);
  const node=root.append('g').selectAll<SVGGElement,GraphNode>('g').data(graph.nodes).join('g')
    .attr('class','graph-node')
    .call(d3.drag<SVGGElement,GraphNode>()
      .on('start',(event,item)=>{if(!event.active)simulation.alphaTarget(.3).restart();item.fx=item.x??null;item.fy=item.y??null})
      .on('drag',(event,item)=>{item.fx=event.x;item.fy=event.y})
      .on('end',(event,item)=>{if(!event.active)simulation.alphaTarget(0);item.fx=null;item.fy=null}));
  node.append('circle').attr('r',item=>Math.min(19,10+item.links)).attr('fill','#d9e8dc');
  node.append('text').text(item=>item.title).attr('y',29).attr('text-anchor','middle');
  node.on('click',(_,item)=>openNote(item.path));
  const endpoint=(value:GraphNode|number|string):GraphNode=>typeof value==='number'?graph.nodes[value]!:typeof value==='string'?graph.nodes.find(item=>item.id===value)??graph.nodes[0]:value;
  simulation.on('tick',()=>{
    link.attr('x1',edge=>endpoint(edge.source).x??0).attr('y1',edge=>endpoint(edge.source).y??0)
      .attr('x2',edge=>endpoint(edge.target).x??0).attr('y2',edge=>endpoint(edge.target).y??0);
    node.attr('transform',item=>`translate(${item.x??0},${item.y??0})`);
  });
}
function linkifyWikilinks(root:HTMLElement){const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);const textNodes:Text[]=[];while(walker.nextNode())if(walker.currentNode.textContent?.includes('[['))textNodes.push(walker.currentNode as Text);for(const textNode of textNodes){const fragment=document.createDocumentFragment();const raw=textNode.textContent||'';const pattern=/\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]/g;let last=0;for(const match of raw.matchAll(pattern)){const index=match.index??0;fragment.append(raw.slice(last,index));const target=match[1].trim();const found=graphNodes.find(item=>item.path.replace(/\.md$/,'').toLocaleLowerCase()===target.toLocaleLowerCase()||item.title.toLocaleLowerCase()===target.toLocaleLowerCase());if(found){const anchor=document.createElement('a');anchor.href='#';anchor.dataset.notePath=found.path;anchor.className='wiki-link';anchor.textContent=match[2]?.trim()||found.title;fragment.append(anchor)}else{const unresolved=document.createElement('span');unresolved.className='wiki-unresolved';unresolved.textContent=match[2]?.trim()||target;fragment.append(unresolved)}last=index+match[0].length}fragment.append(raw.slice(last));textNode.replaceWith(fragment)}}
async function openNote(path:string){const generation=workspaceGeneration;const signal=workspaceAbort.signal;const projectId=activeProjectId;try{const data=await api<{path:string;content:string}>(projectNotesUrl(projectId,path),{signal:signal});if(isStale(generation,signal)||activeProjectId!=projectId)return;selectedNotePath=data.path;selectedNoteHash=await digest(data.content);if(isStale(generation,signal)||activeProjectId!=projectId)return;document.querySelector('#noteHint')!.textContent=data.path;(document.querySelector('#noteActions') as HTMLElement).hidden=false;document.querySelector<HTMLElement>('#noteView')!.dataset.content=data.content;document.querySelector('#noteView')!.innerHTML=DOMPurify.sanitize(await marked.parse(data.content));if(isStale(generation,signal)||activeProjectId!=projectId)return;linkifyWikilinks(document.querySelector<HTMLElement>('#noteView')!);document.querySelectorAll<HTMLAnchorElement>('#noteView a:not([data-note-path])').forEach(a=>{a.target='_blank';a.rel='noopener noreferrer'});document.querySelector<HTMLElement>('#noteView')!.onclick=event=>{const anchor=(event.target as HTMLElement).closest<HTMLAnchorElement>('a[data-note-path]');if(anchor){event.preventDefault();void openNote(anchor.dataset.notePath!)}};}catch(e){reportError(e,generation)}}
async function digest(value:string):Promise<string>{const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value));return [...new Uint8Array(bytes)].map(byte=>byte.toString(16).padStart(2,'0')).join('')}
function editNote(isNew=false){if(isNew){selectedNotePath=null;selectedNoteHash=null;document.querySelector('#noteHint')!.textContent='新建 Markdown 笔记';(document.querySelector('#noteActions') as HTMLElement).hidden=true;document.querySelector('#noteView')!.innerHTML='<label class="editor-path">文件路径<input id="newPath" value="new-note.md" placeholder="目录/文件名.md"></label><textarea id="noteEditor" aria-label="笔记 Markdown 内容"># 新笔记\n\n</textarea><div class="editor-actions"><button id="cancelEdit" class="quiet compact">取消</button><button id="saveNote" class="primary compact">创建笔记</button></div>';}
else{const body=document.querySelector<HTMLElement>('#noteView')!.dataset.content||'';document.querySelector('#noteView')!.innerHTML=`<textarea id="noteEditor" aria-label="笔记 Markdown 内容"></textarea><div class="editor-actions"><button id="cancelEdit" class="quiet compact">取消</button><button id="saveNote" class="primary compact">保存笔记</button></div>`;(document.querySelector('#noteEditor') as HTMLTextAreaElement).value=body;}
document.querySelector('#cancelEdit')!.addEventListener('click',()=>selectedNotePath?void openNote(selectedNotePath):(document.querySelector('#noteView')!.innerHTML='<div class="empty">选择一篇笔记开始阅读</div>'));document.querySelector('#saveNote')!.addEventListener('click',()=>void persistNote(isNew));}
async function persistNote(isNew:boolean){const generation=workspaceGeneration;const signal=workspaceAbort.signal;const projectId=activeProjectId;const content=(document.querySelector('#noteEditor') as HTMLTextAreaElement).value;try{let result:{path:string;sha256:string};if(isNew){const path=(document.querySelector('#newPath') as HTMLInputElement).value.trim();result=await api(projectNotesUrl(projectId)+'?path='+encodeURIComponent(path),{method:'POST',signal:signal,body:JSON.stringify({content})});}else{if(!selectedNotePath)throw new Error('先选择要保存的笔记');result=await api(projectNotesUrl(projectId,selectedNotePath),{method:'PUT',signal:signal,body:JSON.stringify({content,expected_sha256:selectedNoteHash})});}if(isStale(generation,signal)||activeProjectId!=projectId)return;await loadWorkspace();if(isStale(generation,signal)||activeProjectId!=projectId)return;await openNote(result.path);if(isStale(generation,signal)||activeProjectId!=projectId)return;toast(isNew?'笔记已创建':'笔记已保存');}catch(error){reportError(error,generation)}}
function toast(message:string){const el=document.querySelector('#toast')!;el.textContent=message;el.classList.add('show');setTimeout(()=>el.classList.remove('show'),3500)}
async function refreshProjects(preferredId?:string, signal:AbortSignal=workspaceAbort.signal){const generation=workspaceGeneration;const previousId=activeProjectId;const projects=await api<Project[]>('/api/workspace/projects',{signal:signal});if(isStale(generation,signal))return;availableProjects=projects;if(!availableProjects.length)throw new Error('当前工作区没有可用项目');const remembered=preferredId||sessionStorage.getItem('projectId')||'';activeProjectId=availableProjects.some(p=>p.id===remembered)?remembered:(availableProjects.find(p=>p.is_default)||availableProjects[0]).id;sessionStorage.setItem('projectId',activeProjectId);const select=document.querySelector<HTMLSelectElement>('#projectSelect')!;select.replaceChildren(...availableProjects.map(project=>{const option=document.createElement('option');option.value=project.id;option.textContent=project.name+(project.is_default?'（默认）':'');return option}));select.value=activeProjectId;updateProjectActions();if(previousId&&previousId!==activeProjectId){selectedNotePath=null;selectedNoteHash=null;(document.querySelector('#noteActions') as HTMLElement).hidden=true;document.querySelector('#noteView')!.innerHTML='<div class="empty">选择一篇笔记开始阅读</div>';document.querySelector('#noteHint')!.textContent='选择图谱节点查看笔记'}}
function updateProjectActions(){const project=availableProjects.find(item=>item.id===activeProjectId);const setDefault=document.querySelector<HTMLButtonElement>('#setDefaultProject');const remove=document.querySelector<HTMLButtonElement>('#deleteProject');if(setDefault)setDefault.disabled=!project||project.is_default;if(remove)remove.disabled=!project||project.is_default}
async function withButtonLoading(button:HTMLButtonElement,label:string,action:()=>Promise<void>):Promise<void>{if(button.disabled)return;const original=button.textContent||'';button.disabled=true;button.textContent=label;try{await action()}finally{button.disabled=false;button.textContent=original;updateProjectActions()}}
function clearWorkspaceState(){workspaceGeneration++;workspaceAbort.abort();workspaceAbort=new AbortController();sessionStorage.removeItem('userId');sessionStorage.removeItem('projectId');currentUserId='';activeProjectId='';availableProjects=[];graphNodes=[];selectedNotePath=null;selectedNoteHash=null}
async function loadWorkspace(){const generation=workspaceGeneration;const signal=workspaceAbort.signal;const projectId=activeProjectId;if(!activeProjectId){await refreshProjects(undefined,signal);if(isStale(generation,signal))return}if(activeProjectId!=projectId)return;const id=encodeURIComponent(activeProjectId);const summary=await api<DashboardSummary>(`/api/dashboard?project_id=${id}`,{signal:signal});if(isStale(generation,signal)||activeProjectId!=projectId)return;const project=availableProjects.find(item=>item.id===activeProjectId);const name=project?.name||'知识空间';const title=document.querySelector('header h1');if(title)title.textContent=name;document.querySelector('#noteCount')!.textContent=String(summary.notes);document.querySelector('#storage')!.textContent=`${(summary.storage_bytes/1048576).toFixed(1)} MB`;document.querySelector('#vectors')!.textContent=`${summary.vectors.ready} / ${summary.vectors.total}`;document.querySelector('#runtime')!.textContent=summary.runtime.running?'运行中':'未安装/已停止';const graph=await api<Graph>(`/api/workspace/projects/${id}/graph`,{signal:signal});if(isStale(generation,signal)||activeProjectId!=projectId)return;graphNodes=graph.nodes;drawGraph(graph);const list=document.querySelector('#noteList')!;list.replaceChildren();for(const n of graph.nodes){const b=document.createElement('button');b.textContent=n.title;b.title=n.path;b.onclick=()=>openNote(n.path);list.append(b)}filterNotes()}
function filterNotes(){const query=(document.querySelector<HTMLInputElement>('#noteSearch')?.value||'').trim().toLocaleLowerCase();document.querySelectorAll<HTMLButtonElement>('#noteList button').forEach(button=>{button.hidden=!button.textContent!.toLocaleLowerCase().includes(query)&&!button.title.toLocaleLowerCase().includes(query)})}
async function start(){
  shell();installProjectControls();
  let generation=workspaceGeneration;
  let signal=workspaceAbort.signal;
  try{
    const me=await api<{id:string;email:string;is_admin:boolean}>('/api/me',{signal:signal});
    if(isStale(generation,signal))return;
    if(currentUserId&&currentUserId!==me.id)clearWorkspaceState();
    generation=workspaceGeneration;signal=workspaceAbort.signal;
    currentUserId=me.id;sessionStorage.setItem('userId',me.id);
    document.querySelector('#userLabel')!.textContent=me.email;
    (document.querySelector('#adminNav') as HTMLButtonElement).hidden=!me.is_admin;
    await refreshProjects(undefined,signal);
    if(isStale(generation,signal))return;
    await loadWorkspace();
  }catch(e){
    if(isStale(generation,signal)||workspaceAbort.signal.aborted)return;
    token='';sessionStorage.removeItem('token');clearWorkspaceState();authView();return;
  }
  document.querySelector<HTMLSelectElement>('#projectSelect')!.addEventListener('change',async event=>{
    const generation=workspaceGeneration;
    activeProjectId=(event.target as HTMLSelectElement).value;sessionStorage.setItem('projectId',activeProjectId);updateProjectActions();
    selectedNotePath=null;selectedNoteHash=null;(document.querySelector('#noteActions') as HTMLElement).hidden=true;
    document.querySelector('#noteView')!.innerHTML='<div class="empty">选择一篇笔记开始阅读</div>';document.querySelector('#noteHint')!.textContent='选择图谱节点查看笔记';
    try{await loadWorkspace()}catch(error){reportError(error,generation)}
  });
  const createButton=document.querySelector<HTMLButtonElement>('#createProject')!;
  createButton.addEventListener('click',()=>void withButtonLoading(createButton,'创建中…',async()=>{
    const generation=workspaceGeneration;const signal=workspaceAbort.signal;
    const name=window.prompt('输入新项目名称');if(!name?.trim())return;
    try{const project=await api<Project>('/api/workspace/projects',{method:'POST',signal:signal,body:JSON.stringify({name})});if(isStale(generation,signal))return;await refreshProjects(project.id,signal);if(isStale(generation,signal))return;await loadWorkspace();if(isStale(generation,signal))return;toast('项目已创建')}
    catch(error){reportError(error,generation)}
  }).catch(error=>toast(String(error))));
  const defaultButton=document.querySelector<HTMLButtonElement>('#setDefaultProject')!;
  defaultButton.addEventListener('click',()=>void withButtonLoading(defaultButton,'更新中…',async()=>{
    const generation=workspaceGeneration;const signal=workspaceAbort.signal;const projectId=activeProjectId;
    try{await api<Project>(`/api/workspace/projects/${encodeURIComponent(projectId)}/default`,{method:'PUT',signal:signal});if(isStale(generation,signal))return;await refreshProjects(projectId,signal);if(isStale(generation,signal))return;toast('默认项目已更新')}
    catch(error){reportError(error,generation)}
  }).catch(error=>toast(String(error))));
  const deleteButton=document.querySelector<HTMLButtonElement>('#deleteProject')!;
  deleteButton.addEventListener('click',()=>void withButtonLoading(deleteButton,'删除中…',async()=>{
    const generation=workspaceGeneration;const signal=workspaceAbort.signal;const projectId=activeProjectId;
    const project=availableProjects.find(item=>item.id===projectId);if(!project||project.is_default)return;
    if(!window.confirm(`删除“${project.name}”？项目文件会保留，但项目将从列表和索引中移除。`))return;
    try{await api(`/api/workspace/projects/${encodeURIComponent(projectId)}`,{method:'DELETE',signal:signal});if(isStale(generation,signal))return;await refreshProjects(undefined,signal);if(isStale(generation,signal))return;await loadWorkspace();if(isStale(generation,signal))return;toast('项目已移除，文件已保留')}
    catch(error){reportError(error,generation)}
  }).catch(error=>toast(String(error))));
  const restoreButton=document.querySelector<HTMLButtonElement>('#restoreProject')!;
  restoreButton.addEventListener('click',()=>void withButtonLoading(restoreButton,'恢复中…',async()=>{
    const generation=workspaceGeneration;const signal=workspaceAbort.signal;
    try{
      const archived=await api<Project[]>('/api/workspace/projects/archived',{signal:signal});
      if(isStale(generation,signal))return;
      if(!archived.length){toast('没有可恢复的项目');return}
      const choice=window.prompt(`输入要恢复的项目名称：\n${archived.map(item=>item.name).join('\n')}`);
      if(!choice?.trim())return;
      const selected=archived.find(item=>item.name.toLocaleLowerCase()===choice.trim().toLocaleLowerCase());
      if(!selected)throw new Error('没有找到该项目');
      const restored=await api<Project>(`/api/workspace/projects/${encodeURIComponent(selected.id)}/restore`,{method:'POST',signal:signal});
      if(isStale(generation,signal))return;
      await refreshProjects(restored.id,signal);if(isStale(generation,signal))return;await loadWorkspace();if(isStale(generation,signal))return;toast('项目已恢复');
    }catch(error){reportError(error,generation)}
  }).catch(error=>toast(String(error))));
  document.querySelector('#refresh')!.addEventListener('click',()=>{const generation=workspaceGeneration;loadWorkspace().catch(e=>reportError(e,generation))});
  document.querySelector('#newNote')!.addEventListener('click',()=>editNote(true));
  document.querySelector('#editNote')!.addEventListener('click',()=>editNote(false));
  document.querySelector('#noteSearch')!.addEventListener('input',filterNotes);
  document.querySelector('#logout')!.addEventListener('click',()=>{sessionStorage.removeItem('token');token='';clearWorkspaceState();authView()});
  document.querySelector('#settingsNav')!.addEventListener('click',()=>void showSettings());
  document.querySelector('#closeSettings')!.addEventListener('click',()=>togglePanel('settingsPanel',false));
  document.querySelector('#adminNav')!.addEventListener('click',()=>togglePanel('adminPanel',true));
  document.querySelector('#closeAdmin')!.addEventListener('click',()=>togglePanel('adminPanel',false));
  const saveButton=document.querySelector<HTMLButtonElement>('#saveEmbedding')!;
  saveButton.addEventListener('click',()=>void withButtonLoading(saveButton,'保存中…',()=>saveEmbedding(false)).catch(error=>toast(String(error))));
  const testButton=document.querySelector<HTMLButtonElement>('#testEmbedding')!;
  testButton.addEventListener('click',()=>void withButtonLoading(testButton,'测试中…',()=>saveEmbedding(true)).catch(error=>toast(String(error))));
  for(const [id,path,method] of [['checkInstall','/api/installation','GET'],['installMemory','/api/installation/install','POST'],['upgradeMemory','/api/installation/upgrade','POST']] as const)document.querySelector(`#${id}`)!.addEventListener('click',()=>void adminAction(path,method));
}
function togglePanel(id:string,show:boolean){(document.querySelector(`#${id}`) as HTMLElement).hidden=!show}
function parseJsonObject(value:string):Record<string,unknown>{let parsed:unknown;try{parsed=JSON.parse(value) as unknown}catch{throw new Error('高级参数不是有效 JSON')}if(typeof parsed!=='object'||parsed===null||Array.isArray(parsed))throw new Error('高级参数必须是 JSON 对象');return parsed as Record<string,unknown>}
async function showSettings(){const generation=workspaceGeneration;const signal=workspaceAbort.signal;try{const [s,c]=await Promise.all([api<EmbeddingSettings>('/api/setup/embedding',{signal:signal}),api<WorkspaceSettings>('/api/setup/config',{signal:signal})]);if(isStale(generation,signal))return;(document.querySelector('#provider') as HTMLSelectElement).value=s.provider;(document.querySelector('#model') as HTMLInputElement).value=s.model;(document.querySelector('#apiBase') as HTMLInputElement).value=s.api_base||'';(document.querySelector('#dimensions') as HTMLInputElement).value=String(s.dimensions??'');(document.querySelector('#apiKey') as HTMLInputElement).placeholder=s.key_saved?'已保存（留空保留）':'可选';for(const [id,key] of [['defaultSearch','default_search_type'],['vectorK','semantic_vector_k'],['minSimilarity','semantic_min_similarity'],['indexBatch','index_batch_size'],['embeddingBatch','semantic_embedding_batch_size'],['embeddingConcurrency','semantic_embedding_request_concurrency'],['embeddingTimeout','semantic_embedding_timeout'],['syncBatch','semantic_embedding_sync_batch_size'],['rerankerModel','reranker_model'],['rerankerProvider','reranker_provider'],['rerankerCandidates','reranker_candidates'],['env','env'],['logLevel','log_level'],['dateOrder','date_order'],['cliStyle','cli_output_style']] as const)(document.querySelector(`#${id}`) as HTMLInputElement).value=String(c[key]);(document.querySelector('#advancedConfig') as HTMLTextAreaElement).value=JSON.stringify(c.editable_settings,null,2);for(const [id,key] of [['indexChanges','index_changes'],['rerankerEnabled','reranker_enabled'],['readOnly','read_only'],['frontmatter','ensure_frontmatter_on_sync'],['kebab','kebab_filenames']] as const)(document.querySelector(`#${id}`) as HTMLInputElement).checked=Boolean(c[key]);togglePanel('settingsPanel',true)}catch(e){reportError(e,generation)}}
async function saveEmbedding(test:boolean){const generation=workspaceGeneration;const signal=workspaceAbort.signal;const settings={provider:(document.querySelector('#provider') as HTMLSelectElement).value,model:(document.querySelector('#model') as HTMLInputElement).value,api_base:(document.querySelector('#apiBase') as HTMLInputElement).value||null,dimensions:Number((document.querySelector('#dimensions') as HTMLInputElement).value)||null,api_key:(document.querySelector('#apiKey') as HTMLInputElement).value||null,clear_api_key:(document.querySelector('#clearApiKey') as HTMLInputElement).checked};try{if(test){await api('/api/setup/embedding/test',{method:'POST',signal:signal,body:JSON.stringify(settings)});if(isStale(generation,signal))return;toast('嵌入连接成功');return}await api('/api/setup/embedding',{method:'PUT',signal:signal,body:JSON.stringify(settings)});if(isStale(generation,signal))return;const config={default_search_type:(document.querySelector('#defaultSearch') as HTMLSelectElement).value,semantic_vector_k:Number((document.querySelector('#vectorK') as HTMLInputElement).value),semantic_min_similarity:Number((document.querySelector('#minSimilarity') as HTMLInputElement).value),index_batch_size:Number((document.querySelector('#indexBatch') as HTMLInputElement).value),semantic_embedding_batch_size:Number((document.querySelector('#embeddingBatch') as HTMLInputElement).value),semantic_embedding_request_concurrency:Number((document.querySelector('#embeddingConcurrency') as HTMLInputElement).value),semantic_embedding_timeout:Number((document.querySelector('#embeddingTimeout') as HTMLInputElement).value),semantic_embedding_sync_batch_size:Number((document.querySelector('#syncBatch') as HTMLInputElement).value),reranker_model:(document.querySelector('#rerankerModel') as HTMLInputElement).value,reranker_provider:(document.querySelector('#rerankerProvider') as HTMLSelectElement).value,reranker_candidates:Number((document.querySelector('#rerankerCandidates') as HTMLInputElement).value),env:(document.querySelector('#env') as HTMLSelectElement).value,log_level:(document.querySelector('#logLevel') as HTMLSelectElement).value,date_order:(document.querySelector('#dateOrder') as HTMLSelectElement).value,cli_output_style:(document.querySelector('#cliStyle') as HTMLSelectElement).value,index_changes:(document.querySelector('#indexChanges') as HTMLInputElement).checked,reranker_enabled:(document.querySelector('#rerankerEnabled') as HTMLInputElement).checked,read_only:(document.querySelector('#readOnly') as HTMLInputElement).checked,ensure_frontmatter_on_sync:(document.querySelector('#frontmatter') as HTMLInputElement).checked,kebab_filenames:(document.querySelector('#kebab') as HTMLInputElement).checked};const advanced=parseJsonObject((document.querySelector('#advancedConfig') as HTMLTextAreaElement).value);await api('/api/setup/config',{method:'PUT',signal:signal,body:JSON.stringify({...advanced,...config})});if(isStale(generation,signal))return;toast('工作区设置已保存')}catch(e){reportError(e,generation)}}
async function adminAction(path:string,method:string){const generation=workspaceGeneration;const signal=workspaceAbort.signal;try{const result=await api<Record<string,unknown>>(path,{method:method,signal:signal});if(isStale(generation,signal))return;document.querySelector('#adminOutput')!.textContent=JSON.stringify(result,null,2);toast('操作完成')}catch(e){reportError(e,generation)}}
if(token)void start();else authView();



