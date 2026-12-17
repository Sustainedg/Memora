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
  FileText,
  Eye,
  RotateCcw,
  X,
} from "@lucide/vue";
import { renderNote } from "./markdown";
import { api, send, noteUrl, projectsUrl, ApiError, size } from "./api/client";
import {
  current,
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
  filter = ref(""),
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
const nodes = computed(() =>
  graph.value?.nodes.filter((n) =>
    n.path.toLowerCase().includes(filter.value.toLowerCase()),
  ),
);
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
  note.value = undefined;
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
    note.value = result.path;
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
  <div class="library">
    <section class="panel collection">
      <h2>
        <Files />全部笔记 <small>{{ nodes?.length }}</small>
      </h2>
      <input type="search" placeholder="筛选标题或路径" v-model="filter" />
      <button
        v-for="n in nodes"
        :key="n.id"
        :class="{ active: n.path === note }"
        @click="go('notes', n.path)"
      >
        <FileText /><span class="truncate">{{ n.path }}</span>
      </button>
      <p v-if="!nodes?.length">{{ filter ? "无匹配笔记" : "暂无笔记" }}</p>
    </section>
    <section class="panel editor">
      <div v-if="note === undefined" class="empty">
        <Files />
        <h3>选择笔记开始阅读</h3>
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
          <b class="truncate" v-else>{{ path }}</b>
          <div class="spacer"></div>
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
        <p class="error">{{ historyError }}</p>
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
        <textarea
          v-else-if="editing && !preview"
          :disabled="saving"
          v-model="text"
          placeholder="用 Markdown 记录想法，通过 [[笔记名称]] 连接已有笔记…"
        ></textarea>
        <article v-else ref="article"></article>
        <small v-if="editing"
          >{{ text.length }} 字符 · {{ dirty ? "尚未保存" : "未修改" }} · Ctrl S
          保存</small
        >
      </template>
    </section>
  </div>
</template>
