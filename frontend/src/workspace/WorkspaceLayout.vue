<script setup lang="ts">
import { ref, watch, provide, computed, onMounted, onBeforeUnmount } from "vue";
import {
  Files,
  Search,
  Network,
  Settings,
  PanelLeft,
  PanelRight,
  Plus,
  FileText,
  ArrowLeft,
  RefreshCw,
} from "@lucide/vue";
import {
  user,
  graph,
  go,
  choose,
  current,
  page,
  note,
  problem,
  refresh,
  busy,
  projects,
} from "../state";
import { router } from "../navigation";
import { useResource } from "../api/resource";
import { profileKey, type AccountProfile } from "./profile";
import Avatar from "./Avatar.vue";
import Explorer from "./Explorer.vue";
import Finder from "../Finder.vue";
import "./workbench.css";
const profile = useResource<AccountProfile>("me/profile");
provide(profileKey, profile);
const name = computed(
  () =>
    profile.data.value?.display_name || user.value?.email.split("@")[0] || "我",
);
const explorer = ref(!matchMedia("(max-width:800px)").matches),
  links = ref(!matchMedia("(max-width:1100px)").matches);
const finder = ref<InstanceType<typeof Finder>>();
const settings = computed(() => router.currentRoute.value.meta.settings);
const lastNote = ref<{ project: string; path: string }>();
const previous = ref("");
const title = computed(
  () =>
    note.value?.split("/").at(-1)?.replace(/\.md$/i, "") ||
    (note.value === "" ? "新建笔记" : "笔记"),
);
watch(
  router.currentRoute,
  (to, from) => {
    if (
      to.meta.settings &&
      from &&
      !from.meta.settings &&
      from.params.projectId &&
      from.hash !== "#file="
    )
      previous.value = from.fullPath;
    if (
      lastNote.value &&
      to.params.projectId &&
      to.params.projectId !== lastNote.value.project
    )
      lastNote.value = undefined;
    if (page.value === "notes" && note.value)
      lastNote.value = {
        project: String(to.params.projectId),
        path: note.value,
      };
    if (matchMedia("(max-width:800px)").matches) explorer.value = false;
    if (matchMedia("(max-width:1100px)").matches) links.value = false;
  },
  { immediate: true },
);
function back() {
  const route = previous.value;
  if (
    route &&
    projects.value.some((p) => p.id === router.resolve(route).params.projectId)
  )
    void router.push(route);
  else void go("home");
}
function openNotes() {
  const last = lastNote.value;
  if (page.value === "notes" && current.value) return;
  if (current.value)
    void go(
      "notes",
      last?.project === current.value.id ? last.path : undefined,
    );
  else void go("home");
}
function find() {
  if (!graph.value && current.value) void refresh(undefined, true);
  finder.value?.open();
}
function shortcut(e: KeyboardEvent) {
  if (e.isComposing || document.querySelector("dialog[open]")) return;
  if (e.key === "Escape") {
    if (settings.value) {
      back();
      return;
    }
    if (matchMedia("(max-width:800px)").matches) explorer.value = false;
    if (matchMedia("(max-width:1100px)").matches) links.value = false;
  }
  if (settings.value || !(e.ctrlKey || e.metaKey)) return;
  if (e.key === "k") {
    e.preventDefault();
    find();
  }
  if (e.key === ",") {
    e.preventDefault();
    void go("profile");
  }
}
onMounted(() => window.addEventListener("keydown", shortcut));
onBeforeUnmount(() => window.removeEventListener("keydown", shortcut));
</script>
<template>
  <div v-if="user" class="vault">
    <template v-if="!settings">
      <div class="rail">
        <img class="mark" src="/logo.svg" alt="Memora" />
        <button
          title="文件列表"
          :class="{ selected: explorer }"
          @click="explorer = !explorer"
        >
          <Files />
        </button>
        <button title="搜索笔记 Ctrl K" @click="find"><Search /></button>
        <button
          title="知识图谱"
          :disabled="!current"
          :class="{ selected: page === 'graph' }"
          @click="go('graph')"
        >
          <Network />
        </button>
        <div class="spacer"></div>
        <button title="设置中心" @click="go('profile')"><Settings /></button>
        <button title="个人资料" @click="go('profile')">
          <Avatar :name="name" :pixels="profile.data.value?.avatar_rgba" />
        </button>
      </div>
      <button
        v-if="explorer"
        class="veil leftveil"
        aria-label="收起目录"
        @click="explorer = false"
      ></button>
      <div v-if="explorer" class="explorer">
        <Explorer @find="find" @choose="choose" />
        <div class="identity">
          <button @click="go('profile')">
            <Avatar
              :name="name"
              :pixels="profile.data.value?.avatar_rgba"
            /><span class="truncate">{{ name }}</span>
          </button>
          <button title="设置中心" @click="go('profile')"><Settings /></button>
        </div></div
    ></template>
    <div class="desk" :class="{ linked: links }">
      <div v-if="settings" class="tabbar">
        <button @click="back"><ArrowLeft />返回笔记</button
        ><span class="divider"></span>设置中心
      </div>
      <div v-else class="tabbar">
        <button title="切换文件列表" @click="explorer = !explorer">
          <PanelLeft />
        </button>
        <button
          class="tab"
          :class="{ chosen: page === 'notes' }"
          @click="openNotes"
        >
          <FileText /><span class="truncate">{{
            page === "graph"
              ? lastNote?.path.split("/").at(-1)?.replace(/\.md$/i, "") ||
                "笔记"
              : title
          }}</span>
        </button>
        <button
          class="tab"
          :class="{ chosen: page === 'graph' }"
          :disabled="!current"
          @click="go('graph')"
        >
          <Network /><span>知识图谱</span>
        </button>
        <button title="新建笔记" :disabled="!current" @click="go('notes', '')">
          <Plus />
        </button>
        <div class="spacer"></div>
        <button title="搜索笔记" @click="find"><Search /></button>
        <button
          class="desktop"
          title="刷新项目"
          :disabled="busy"
          @click="refresh()"
        >
          <RefreshCw :class="{ spin: busy }" />
        </button>
        <button
          v-if="page === 'notes'"
          title="切换关联面板"
          @click="links = !links"
        >
          <PanelRight />
        </button>
      </div>
      <div v-if="problem" role="alert" class="alert">
        {{ problem }}<button @click="refresh()">重试</button
        ><button @click="go('projects')">管理项目</button>
      </div>
      <button
        v-if="links && page === 'notes'"
        class="veil rightveil"
        aria-label="收起关联"
        @click="links = false"
      ></button>
      <RouterView
        v-if="
          !$route.params.projectId || current?.id === $route.params.projectId
        "
        :key="String($route.params.projectId || 'global')"
      />
    </div>
    <Finder ref="finder" />
  </div>
</template>
