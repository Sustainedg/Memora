<script setup lang="ts">
import { ref, watch, computed, onBeforeUnmount, nextTick } from "vue";
import { Search, X, ArrowUpRight } from "@lucide/vue";
import {
  current,
  graph,
  availableProjects as projects,
  go,
  choose,
} from "./state";
import { createSearch, searchPreview, type Mode } from "./search";
const dialog = ref<HTMLDialogElement>(),
  input = ref<HTMLInputElement>(),
  query = ref(""),
  mode = ref<Mode | "local">("local"),
  ids = ref<string[]>([]);
const { busy, error, hits, reset, run } = createSearch();
const local = computed(
  () =>
    graph.value?.nodes.filter((n) =>
      n.path.toLowerCase().includes(query.value.trim().toLowerCase()),
    ) ?? [],
);
const selected = computed(() =>
  projects.value.filter((p) => ids.value.includes(p.id)),
);
function open() {
  if (dialog.value?.open) return;
  query.value = "";
  mode.value = "local";
  ids.value = current.value ? [current.value.id] : [];
  dialog.value?.showModal();
  void nextTick(() => input.value?.focus());
}
defineExpose({ open });
watch([query, mode, ids], reset, { flush: "sync" });
watch(projects, () => {
  ids.value = selected.value.map((p) => p.id);
});
onBeforeUnmount(reset);
function submit() {
  if (mode.value !== "local") void run(query.value, ids.value, mode.value);
}
function visit(id: string, path: string) {
  dialog.value?.close();
  if (current.value?.id === id) go("notes", path);
  else void choose(id, path);
}
</script>
<template>
  <dialog ref="dialog" aria-label="搜索笔记" @close="reset">
    <form @submit.prevent="submit">
      <div class="row">
        <Search /><input
          ref="input"
          v-model="query"
          maxlength="256"
          aria-label="搜索内容"
          :placeholder="
            mode === 'local'
              ? '搜索当前项目的标题或路径'
              : '输入关键词或描述想找的内容'
          "
        /><button type="button" aria-label="关闭搜索" @click="dialog?.close()">
          <X />
        </button>
      </div>
      <div class="modes">
        <button
          type="button"
          :aria-pressed="mode === 'local'"
          @click="mode = 'local'"
        >
          当前项目</button
        ><button
          type="button"
          :aria-pressed="mode !== 'local'"
          @click="mode = 'indexed'"
        >
          跨项目搜索
        </button>
      </div>
      <template v-if="mode !== 'local'">
        <fieldset>
          <legend>
            搜索范围 · 已选 {{ ids.length }} / {{ projects.length }}
          </legend>
          <div class="scope">
            <label v-for="p in projects" :key="p.id"
              ><input
                type="checkbox"
                v-model="ids"
                :value="p.id"
                :disabled="ids.length >= 32 && !ids.includes(p.id)"
              />{{ p.name }}</label
            >
          </div>
        </fieldset>
        <div class="row">
          <select v-model="mode" aria-label="搜索方式">
            <option value="indexed">全文 · 匹配关键词</option>
            <option value="vector">语义 · 匹配含义</option>
            <option value="hybrid">混合 · 关键词和含义</option></select
          ><button
            class="primary"
            :disabled="busy || !query.trim() || !ids.length"
          >
            {{ busy ? "搜索中…" : "搜索" }}
          </button>
        </div>
        <small
          >最多选 32 个项目。请先同步项目，语义和混合搜索还需向量索引。</small
        >
      </template>
    </form>
    <div class="results" aria-live="polite">
      <template v-if="mode === 'local'"
        ><button
          v-for="n in local"
          :key="n.id"
          @click="visit(current!.id, n.path)"
        >
          {{ n.path }}
        </button>
        <p v-if="!local.length">没有匹配的笔记</p></template
      >
      <p v-else-if="error" class="error">{{ error }}</p>
      <template v-else-if="hits"
        ><p>
          {{
            hits.length
              ? "找到 " + hits.length + " 条结果"
              : "没有匹配的笔记，请更换关键词或检查索引状态"
          }}
        </p>
        <button
          class="hit"
          v-for="h in hits"
          :key="h.project_id + h.path"
          @click="visit(h.project_id, h.path)"
        >
          <span
            ><small>{{
              selected.find((p) => p.id === h.project_id)?.name
            }}</small
            ><b>{{ h.path }}</b
            ><span>{{ searchPreview(h.preview) }}</span></span
          ><ArrowUpRight />
        </button>
      </template>
    </div>
  </dialog>
</template>
<style scoped>
dialog {
  width: min(620px, 94vw);
  max-height: 84dvh;
  margin: 8dvh auto;
}
.modes,
.scope,
label {
  display: flex;
  gap: 6px;
  align-items: center;
}
.modes {
  margin: 14px 0;
  background: #f2f5f3;
  border-radius: 10px;
  padding: 4px;
}
.modes button {
  flex: 1;
  justify-content: center;
}
.modes [aria-pressed="true"] {
  background: white;
  color: #176750;
  box-shadow: 0 1px 4px #19473619;
}
fieldset {
  margin: 0 0 14px;
  padding: 10px;
  min-width: 0;
}
.scope {
  flex-wrap: wrap;
  max-height: 130px;
  overflow: auto;
}
label {
  overflow-wrap: anywhere;
  background: #f2f6f4;
  padding: 6px 10px;
  border-radius: 8px;
  cursor: pointer;
}
input[type="checkbox"] {
  flex: none;
  width: 15px;
  height: 15px;
  accent-color: #176750;
}
select {
  flex: 1;
  min-width: 0;
}
small {
  display: block;
  margin: 8px 0;
  color: #62736c;
  line-height: 1.5;
}
.hit {
  height: auto;
  justify-content: space-between;
  border-bottom: 1px solid var(--line);
  padding: 12px;
  line-height: 1.55;
}
.hit small {
  color: #176750;
  margin: 0;
}
.hit b {
  display: block;
}
.hit span span {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  color: #60706b;
  font-weight: 400;
}
</style>
