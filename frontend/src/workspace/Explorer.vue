<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  Folder,
  ChevronDown,
  ChevronRight,
  FileText,
  FilePlus2,
  Search,
  ChevronsUpDown,
  FolderCog,
  X,
} from "@lucide/vue";
import {
  current,
  availableProjects as projects,
  note,
  graph,
  go,
  busy,
} from "../state";
import { visibleFiles } from "./tree";
const emit = defineEmits<{ choose: [id: string]; find: [] }>();
const collapsed = ref(new Set<string>()),
  filter = ref("");
const rows = computed(() =>
  visibleFiles(
    graph.value?.nodes.map((n) => n.path) ?? [],
    collapsed.value,
    filter.value,
  ),
);
watch(
  () => current.value?.id,
  () => {
    collapsed.value.clear();
    filter.value = "";
  },
);
watch(note, (path) => {
  if (path)
    for (const dir of collapsed.value)
      if (path.startsWith(dir + "/")) collapsed.value.delete(dir);
});
function toggle(path: string) {
  if (collapsed.value.has(path)) collapsed.value.delete(path);
  else collapsed.value.add(path);
}
</script>
<template>
  <div class="vault-picker">
    <Folder /><span class="truncate">{{ current?.name || "选择项目" }}</span
    ><ChevronsUpDown />
    <select
      aria-label="切换项目"
      :value="current?.id || ''"
      @change="emit('choose', ($event.target as HTMLSelectElement).value)"
    >
      <option disabled value="">选择项目</option>
      <option v-for="p in projects" :key="p.id" :value="p.id">
        {{ p.name }}
      </option>
    </select>
  </div>
  <div class="filterbar">
    <Search /><input
      v-model="filter"
      placeholder="筛选笔记"
      aria-label="筛选笔记"
    /><button v-if="filter" title="清除筛选" @click="filter = ''"><X /></button
    ><button v-else title="全文搜索" @click="emit('find')">
      <kbd>Ctrl K</kbd>
    </button>
  </div>
  <div class="treehead">
    <b>文件</b><small>{{ graph?.nodes.length }}</small>
    <div class="spacer"></div>
    <button title="管理项目" @click="go('projects')"><FolderCog /></button>
    <button title="新建笔记" :disabled="!current" @click="go('notes', '')">
      <FilePlus2 />
    </button>
  </div>
  <div class="tree">
    <button
      v-for="item in rows"
      :key="item.path"
      :title="item.path"
      :style="{ paddingLeft: 10 + item.depth * 14 + 'px' }"
      :class="{ selected: note === item.path }"
      @click="item.folder ? toggle(item.path) : go('notes', item.path)"
    >
      <template v-if="item.folder"
        ><ChevronRight v-if="collapsed.has(item.path) && !filter" /><ChevronDown
          v-else /><Folder
      /></template>
      <FileText v-else /><span class="truncate">{{ item.name }}</span>
    </button>
    <p v-if="!rows.length">
      {{ busy ? "加载中…" : filter ? "未找到匹配的笔记" : "还没有笔记" }}
    </p>
  </div>
</template>
