<script setup lang="ts">
import {
  ref,
  watch,
  watchEffect,
  computed,
  onBeforeUnmount,
  onMounted,
} from "vue";
import {
  Files,
  PenLine,
  History,
  Save,
  Link2,
  Eye,
  RotateCcw,
  X,
} from "@lucide/vue";
import { router, destination } from "./navigation";
import { rememberNote, resumeNote } from "./workspace/reading";
import NoteLinks from "./workspace/NoteLinks.vue";
import { renderNote } from "./markdown";
import { api, send, noteUrl, projectsUrl, ApiError, size } from "./api/client";
import {
  current,
  user,
  graph,
  note,
  go,
  dirty,
  toast,
  refresh,
  canLeave,
} from "./state";
type Version = { id: string; timestamp: number; size: number };
type Doc = { content: string; sha256: string; path: string };
const id = current.value!.id;
const path = ref(""),
  text = ref(""),
  original = ref(""),
  hash = ref(""),
  editing = ref(false),
  preview = ref(false),
  saving = ref(false),
  loading = ref(false),
  error = ref(""),
  conflict = ref(false),
  history = ref<Version[]>(),
  snapshot = ref<string>(),
  historyError = ref("");
const article = ref<HTMLElement>();
watchEffect(
  () => {
    article.value?.replaceChildren(
      renderNote(text.value, graph.value?.nodes || [], (path) =>
        go("notes", path),
      ),
    );
  },
  { flush: "post" },
);
const title = computed(() =>
  path.value.split("/").at(-1)?.replace(/\.md$/i, ""),
);
watch(
  [graph, note],
  ([data, file]) => {
    const first =
      data && user.value
        ? resumeNote(user.value.id, id, data.nodes)
        : undefined;
    if (
      first &&
      file === undefined &&
      router.currentRoute.value.name === "notes" &&
      router.currentRoute.value.params.projectId === id
    ) {
      void router.replace(destination("notes", id, first.path));
    }
  },
  { immediate: true },
);
const content = ref<HTMLTextAreaElement>();
const partial = ref<string>();
const matches = computed(() =>
  partial.value === undefined
    ? []
    : (graph.value?.nodes
        .filter(
          (n) =>
            n.path !== note.value &&
            n.path.toLowerCase().includes(partial.value!.toLowerCase()),
        )
        .slice(0, 6) ?? []),
);
function complete() {
  const field = content.value;
  partial.value = field?.value
    .slice(0, field.selectionStart)
    .match(/\[\[([^\[\]\n]*)$/)?.[1];
}
function insert(target: string) {
  const field = content.value;
  if (!field || partial.value === undefined) return;
  const start = field.selectionStart;
  if (!field.value.slice(0, start).endsWith("[[" + partial.value)) {
    partial.value = undefined;
    return;
  }
  const end = field.value.slice(start, start + 2) === "]]" ? start + 2 : start;
  field.setRangeText(
    target.replace(/\.md$/i, "") + "]]",
    start - partial.value.length,
    end,
    "end",
  );
  text.value = field.value;
  partial.value = undefined;
  field.focus();
}
let seq = 0,
  revisionSeq = 0;
watch(
  [text, path, editing],
  () => {
    dirty.value =
      editing.value &&
      (text.value !== original.value || (!note.value && !!path.value));
  },
  { flush: "sync" },
);
async function load(file?: string) {
  partial.value = undefined;
  const ticket = ++seq;
  revisionSeq++;
  history.value = undefined;
  historyError.value = "";
  error.value = "";
  conflict.value = false;
  preview.value = false;
  editing.value = false;
  text.value = original.value = hash.value = "";
  path.value = file || "";
  editing.value = file === "";
  loading.value = !!file;
  if (!file) return;
  try {
    const doc = await api<Doc>(noteUrl(id, file));
    if (ticket !== seq) return;
    if (user.value && current.value?.id === id)
      rememberNote(user.value.id, id, file);
    original.value = text.value = doc.content;
    hash.value = doc.sha256;
  } catch (e) {
    if (ticket === seq) error.value = (e as Error).message;
  } finally {
    if (ticket === seq) loading.value = false;
  }
}
watch(note, load, { immediate: true });
function cancel() {
  if (canLeave()) {
    if (note.value) load(note.value);
    else goEmpty();
  }
}
function goEmpty() {
  dirty.value = false;
  void go("notes");
}
async function save() {
  if (saving.value || !editing.value) return;
  let target = path.value.trim();
  if (!target) {
    toast("请先填写笔记名称");
    return;
  }
  if (!/\.md$/i.test(target)) target += ".md";
  if (target.split("/").some((x) => !x || x === "." || x === "..")) {
    toast("请检查文件路径");
    return;
  }
  const ticket = seq;
  saving.value = true;
  conflict.value = false;
  try {
    const created = !note.value;
    const result = await send<{ path: string; sha256: string }>(
      created
        ? projectsUrl + "/" + id + "/notes?path=" + encodeURIComponent(target)
        : noteUrl(id, target),
      created ? "POST" : "PUT",
      { content: text.value, expected_sha256: hash.value || undefined },
    );
    if (ticket !== seq) return;
    editing.value = false;
    original.value = text.value;
    hash.value = result.sha256;
    if (created) void router.replace(destination("notes", id, result.path));
    toast("笔记已保存");
    void refresh(id);
  } catch (e) {
    if (ticket === seq) {
      if (note.value && e instanceof ApiError && e.status === 409)
        conflict.value = true;
      else toast(e);
    }
  } finally {
    saving.value = false;
  }
}
async function versions(rev?: string) {
  const ticket = ++revisionSeq;
  const url =
    projectsUrl + "/" + id + "/history?path=" + encodeURIComponent(path.value);
  historyError.value = "";
  snapshot.value = undefined;
  try {
    if (rev) {
      const doc = await api<{ content: string }>(url + "&revision=" + rev);
      if (ticket === revisionSeq) snapshot.value = doc.content;
    } else {
      const list = await api<Version[]>(url);
      if (ticket === revisionSeq) history.value = list;
    }
  } catch (e) {
    if (ticket === revisionSeq) historyError.value = (e as Error).message;
  }
}
function restore() {
  if (snapshot.value === undefined) return;
  text.value = snapshot.value;
  editing.value = true;
  preview.value = false;
  history.value = undefined;
  toast("已载入旧版本，保存后生效");
}
function shortcut(e: KeyboardEvent) {
  if ((e.ctrlKey || e.metaKey) && e.key === "s") {
    e.preventDefault();
    void save();
  }
}
onMounted(() => window.addEventListener("keydown", shortcut));
onBeforeUnmount(() => {
  seq++;
  revisionSeq++;
  window.removeEventListener("keydown", shortcut);
});
</script>
<template>
  <div class="writing">
    <section class="editor">
      <div v-if="note === undefined" class="empty">
        <Files />
        <h3>{{ graph ? "开始你的第一篇笔记" : "正在加载笔记…" }}</h3>
        <p v-if="graph">在正文中输入 [[ ，把两篇笔记连接起来。</p>
        <button class="primary" @click="go('notes', '')">新建笔记</button>
      </div>
      <p v-else-if="loading">正在读取…</p>
      <div v-else-if="error" class="alert">
        {{ error }} <button @click="load(note)">重试</button>
      </div>
      <template v-else>
        <div class="row wrap">
          <input
            v-if="note === ''"
            class="titleinput"
            v-model="path"
            placeholder="笔记名称，如 读书/随笔"
            :disabled="saving"
          />
          <span class="truncate breadcrumb" v-else
            >{{ current?.name }}　/　{{
              path.replace(/\.md$/i, "").split("/").join("　/　")
            }}</span
          >
          <template v-if="editing"
            ><button @click="preview = !preview">
              <Eye />{{ preview ? "编辑" : "预览" }}</button
            ><button @click="cancel" :disabled="saving">取消</button
            ><button class="primary" :disabled="saving" @click="save">
              <Save />保存
            </button></template
          >
          <template v-else
            ><button @click="versions()"><History />版本历史</button
            ><button
              class="outline"
              @click="
                history = undefined;
                revisionSeq++;
                editing = true;
                preview = false;
              "
            >
              <PenLine />编辑
            </button></template
          >
        </div>
        <div v-if="conflict" class="alert">
          笔记已有新版本。请复制当前草稿后再重新加载。<button @click="cancel">
            重新加载
          </button>
        </div>
        <p v-if="historyError" class="error">{{ historyError }}</p>
        <div v-if="history" class="history">
          <div class="row">
            <b>历史版本 · 最近 30 次修改</b
            ><button
              @click="
                history = undefined;
                revisionSeq++;
              "
            >
              <X />
            </button>
          </div>
          <p v-if="!history.length">
            还没有旧版本。通过平台编辑保存后会自动保留。
          </p>
          <button v-for="v in history" :key="v.id" @click="versions(v.id)">
            <History />{{ new Date(v.timestamp).toLocaleString() }} ·
            {{ size(v.size) }}
          </button>
          <template v-if="snapshot !== undefined">
            <pre>{{ snapshot }}</pre>
            <button class="outline" @click="restore">
              <RotateCcw />恢复到编辑器
            </button></template
          >
        </div>
        <template v-else-if="editing && !preview">
          <div v-if="matches.length" class="suggestions">
            <button
              v-for="item in matches"
              :key="item.path"
              @mousedown.prevent
              @click="insert(item.path)"
            >
              <Link2 /><span class="truncate">{{ item.path }}</span>
            </button>
          </div>
          <textarea
            ref="content"
            @input="complete"
            @click="complete"
            @keyup.home="complete"
            @keyup.end="complete"
            @keyup.up="complete"
            @keyup.down="complete"
            @keyup.left="complete"
            @keyup.right="complete"
            @keydown.esc="partial = undefined"
            @keydown.enter="
              (e) => {
                if (!e.isComposing && matches[0]) {
                  e.preventDefault();
                  insert(matches[0].path);
                }
              }
            "
            :disabled="saving"
            v-model="text"
            placeholder="用 Markdown 记录想法，通过 [[笔记名称]] 连接已有笔记…"
          ></textarea>
        </template>
        <div v-else class="paper" :key="path">
          <h1 v-if="!/^#\s/.test(text.trim())">{{ title }}</h1>
          <article ref="article"></article>
        </div>

        <small v-if="editing"
          >{{ text.length }} 字符 · {{ dirty ? "尚未保存" : "未修改" }} · Ctrl S
          保存</small
        >
      </template>
      <div class="docstatus" v-if="!editing">
        <span>{{ text.length }} 字符</span
        ><span>{{ graph?.nodes.length ?? "—" }} 篇笔记</span>
      </div>
    </section>
    <NoteLinks />
  </div>
</template>
<style scoped>
.writing {
  display: flex;
  min-height: 0;
  flex: 1;
}
.writing .editor {
  min-width: 0;
  min-height: 0;
  flex: 1;
  padding: 0 22px 12px;
  overflow: auto;
  gap: 12px;
}
.editor > .row {
  position: sticky;
  top: 0;
  background: white;
  padding: 7px 0;
  border-bottom: 1px solid #efedf2;
  z-index: 1;
  font-size: 13px;
}
.breadcrumb {
  flex: 1;
  color: var(--muted);
}
.editor .paper,
.editor textarea,
.suggestions {
  width: min(100%, 760px);
  margin: 0 auto;
}
.editor .paper {
  padding: clamp(10px, 3vw, 48px) clamp(0px, 2vw, 32px) 48px;
  overflow-wrap: anywhere;
}
.editor article {
  padding: 0;
  font-size: 16px;
  line-height: 1.95;
}
.paper h1,
.paper :deep(h1) {
  font-size: clamp(24px, 2.2vw, 34px);
  letter-spacing: -0.6px;
  line-height: 1.4;
}
.paper :deep(h2) {
  margin-top: 1.5em;
}
.paper :deep(a) {
  text-decoration: underline;
  text-underline-offset: 3px;
  color: var(--green);
  cursor: pointer;
}
.paper :deep(blockquote) {
  border-left: 3px solid #9475dc;
  margin: 1em 0;
  padding: 1px 18px;
  background: #f6f3fc;
}
.paper :deep(pre) {
  background: #f5f4f8;
}
.docstatus {
  display: flex;
  justify-content: flex-end;
  gap: 18px;
  margin-top: auto;
  font-size: 12px;
  color: var(--muted);
}
.suggestions {
  background: #f7f5fc;
  padding: 6px;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.suggestions button {
  max-width: 100%;
}
.suggestions button:first-child {
  color: var(--green);
}
.editor textarea {
  padding: 18px 0;
  line-height: 1.9;
}
@media (max-width: 800px) {
  .writing .editor {
    padding: 0 14px 10px;
  }
  .editor .paper {
    padding: 12px 2px 40px;
  }
  .editor > .row {
    gap: 3px;
  }
  .editor > .row .spacer {
    display: none;
  }
  .breadcrumb {
    min-width: 48px;
  }
}
</style>
