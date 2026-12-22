<script setup lang="ts">
import Members from "./Members.vue";

import { computed, ref, watch, onMounted, onBeforeUnmount } from "vue";
import {
  FolderOpen,
  Plus,
  Archive,
  RotateCcw,
  Star,
  ArrowUpRight,
  ClipboardCopy,
  Pencil,
} from "@lucide/vue";
import type { Project, WorkspaceStorage } from "./api/contracts";
import { api, send, projectsUrl, storageUrl } from "./api/client";
import { useResource } from "./api/resource";
import { projects, current, choose, refresh, toast } from "./state";
const archived = ref<Project[]>([]),
  shared = ref(false),
  name = ref(""),
  pending = ref(false),
  show = ref(false),
  error = ref(""),
  editing = ref<Project | null>(null),
  renameName = ref(""),
  renameMove = ref(false),
  renameError = ref("");
let alive = true,
  renameKey = "",
  renameSignature = "";
onBeforeUnmount(() => (alive = false));
const storage = useResource<WorkspaceStorage>(storageUrl);
const copied = ref("");
const renameTarget = computed(() => renameName.value.trim());
const caseOnly = computed(() => {
  const current = editing.value?.name;
  const target = renameTarget.value;
  return Boolean(
    current &&
    target &&
    target !== current &&
    target.toLocaleLowerCase() === current.toLocaleLowerCase(),
  );
});
function requestKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(18)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
function openRename(p: Project) {
  if (pending.value) return;
  editing.value = p;
  renameName.value = p.name;
  renameMove.value = false;
  renameError.value = "";
  renameKey = "";
  renameSignature = "";
}
function closeRename() {
  if (!pending.value) editing.value = null;
}
watch(projects, () => {
  if (
    editing.value &&
    !projects.value.some((item) => item.id === editing.value?.id)
  ) {
    editing.value = null;
    renameError.value = "";
    renameKey = "";
    renameSignature = "";
  }
});
async function rename() {
  if (pending.value || !editing.value) return;
  const target = editing.value;
  const next = renameTarget.value;
  if (!next) {
    renameError.value = "请输入新名称";
    return;
  }
  if (next === target.name && !renameMove.value) {
    renameError.value = "请输入与当前名称不同的名称，或选择同步修改项目目录";
    return;
  }
  const signature = JSON.stringify([
    target.id,
    target.revision,
    next,
    renameMove.value,
  ]);
  if (signature !== renameSignature) {
    renameSignature = signature;
    renameKey = requestKey();
  }
  const requestId = renameKey;
  const moving = renameMove.value;
  pending.value = true;
  renameError.value = "";
  try {
    await send<Project>(projectsUrl + "/" + target.id + "/name", "PATCH", {
      name: next,
      move_directory: moving,
      expected_version: target.revision,
      request_id: requestId,
    });
    if (!alive || !projects.value.some((item) => item.id === target.id)) return;
    editing.value = null;
    renameKey = "";
    renameSignature = "";
    toast(moving ? "已更新项目名称并移动项目目录" : "已更新项目名称");
    await Promise.all([refresh(), storage.load()]);
  } catch (e) {
    if (!alive || !projects.value.some((item) => item.id === target.id)) return;
    renameError.value = (e as Error).message;
    toast(e);
  } finally {
    if (alive) pending.value = false;
  }
}
async function copyPath(path: string) {
  try {
    await navigator.clipboard.writeText(path);
    copied.value = path;
    setTimeout(() => {
      if (copied.value === path) copied.value = "";
    }, 2000);
  } catch {
    toast("复制失败，请手动选择文本复制");
  }
}
const statusLabel: Record<string, string> = {
  missing: "目录缺失",
  conflict: "目录异常",
};
let key = "",
  last = "";
async function list() {
  try {
    archived.value = await api<Project[]>(projectsUrl + "/archived");
    error.value = "";
  } catch (e) {
    error.value = (e as Error).message;
  }
}
onMounted(list);
async function act(
  action: "create" | "archive" | "restore" | "default",
  p?: Project,
) {
  if (pending.value) return;
  if (
    action === "archive" &&
    !confirm(
      "归档「" +
        p?.name +
        "」？文件和版本历史将保留，共享项目的成员授权将全部撤销。",
    )
  )
    return;
  pending.value = true;
  try {
    if (action === "create") {
      const signature = JSON.stringify([name.value, shared.value]);
      if (last !== signature) {
        last = signature;
        key = requestKey();
      }
      const created = await send<Project>(projectsUrl, "POST", {
        name: name.value,
        shared: shared.value,
        request_id: key,
      });
      if (!alive) return;
      shared.value = false;
      name.value = "";
      last = "";
      toast("已创建项目");
      await choose(created.id);
      return;
    }
    const suffix = action === "archive" ? "" : "/" + action;
    await send(
      projectsUrl + "/" + p!.id + suffix,
      action === "archive" ? "DELETE" : action === "default" ? "PUT" : "POST",
    );
    if (!alive) return;
    toast(
      action === "archive"
        ? "项目已归档"
        : action === "restore"
          ? "已恢复项目"
          : "已更新默认项目",
    );
    await Promise.all([list(), refresh(), storage.load()]);
  } catch (e) {
    if (alive) toast(e);
  } finally {
    pending.value = false;
  }
}
</script>
<template>
  <h1>我的项目</h1>
  <p>每个项目单独保存笔记和图谱。切换项目不会改变默认项目。</p>
  <form class="panel row create" @submit.prevent="act('create')">
    <input
      v-model.trim="name"
      maxlength="64"
      required
      placeholder="输入新项目名称"
    /><select v-model="shared" aria-label="项目类型" :disabled="pending">
      <option :value="false">个人私有</option>
      <option :value="true">共享项目（初始无成员）</option></select
    ><button class="primary" :disabled="pending || !name">
      <Plus />创建项目
    </button>
  </form>
  <form v-if="editing" class="panel rename" @submit.prevent="rename">
    <div class="head">
      <h2><Pencil />修改项目名称</h2>
      <button
        type="button"
        class="outline"
        :disabled="pending"
        @click="closeRename"
      >
        取消
      </button>
    </div>
    <p>
      当前名称：<b>{{ editing.name }}</b>
    </p>
    <p>
      完成后名称：<b>{{ renameTarget || "（请输入）" }}</b>
    </p>
    <p v-if="editing.visibility === 'agent_private'">
      Agent 私有项目会同步更新所属 Agent 名称，不改变项目归属和成员授权。
    </p>
    <label class="row">
      <input
        v-model="renameName"
        aria-label="新项目名称"
        maxlength="64"
        required
        :disabled="pending"
      />
      <span class="row">
        <input
          v-model="renameMove"
          type="checkbox"
          :disabled="pending"
        />同时修改项目目录（文件夹）
      </span>
    </label>
    <template v-if="renameMove">
      <p class="warning">
        同步修改项目目录会影响单库同步路径。系统会预检目标占用、原目录缺失和外部同步冲突，状态不明时停止且不覆盖已有内容，请先暂停同步并确认没有外部同步冲突。
      </p>
      <p class="warning">仅大小写变化时会使用任务独占的临时中间名完成改名。</p>
      <p v-if="caseOnly" class="warning">
        检测到仅大小写变化，将先使用临时中间名再完成目录改名。
      </p>
      <p v-if="storage.data.value?.shared_engine" class="warning">
        共享引擎模式下会遵守实例锁顺序并短暂停用引擎，可能影响同一引擎上的其他项目访问。
      </p>
    </template>
    <p v-if="renameError" class="error" role="alert">{{ renameError }}</p>
    <div class="row">
      <button
        type="submit"
        class="primary"
        :disabled="pending || !renameTarget"
      >
        {{ renameMove ? "改名并移动目录" : "保存名称" }}
      </button>
    </div>
  </form>
  <div class="tabs">
    <button :class="{ active: !show }" @click="show = false">
      使用中 {{ projects.length }}</button
    ><button :class="{ active: show }" @click="show = true">
      已归档 {{ archived.length }}
    </button>
  </div>
  <section class="panel">
    <p class="error" v-if="error">
      {{ error }}<button @click="list">重试</button>
    </p>
    <div
      class="projectrow row wrap"
      v-for="p in show ? archived : projects"
      :key="p.id"
    >
      <span class="avatar"><FolderOpen /></span>
      <div class="truncate">
        <b>{{ p.name }}</b>
        <small v-if="p.visibility === 'agent_private'">Agent 私有</small>
        <small v-if="p.visibility === 'workspace_shared'">共享项目</small
        ><small v-if="p.is_default">默认</small>
        <p>
          {{ new Date(p.created_at).toLocaleDateString() }} 创建
          {{ current?.id === p.id ? " · 当前项目" : "" }}
        </p>
      </div>
      <div class="spacer"></div>
      <button v-if="show" :disabled="pending" @click="act('restore', p)">
        <RotateCcw />恢复
      </button>
      <template v-else
        ><button :disabled="pending" @click="openRename(p)">
          <Pencil />改名称</button
        ><button
          v-if="!p.is_default"
          :disabled="pending"
          @click="act('default', p)"
        >
          <Star />设为默认</button
        ><button
          v-if="!p.is_default"
          :disabled="pending"
          @click="act('archive', p)"
        >
          <Archive />归档</button
        ><button class="outline" @click="choose(p.id)">
          打开<ArrowUpRight /></button
      ></template>
      <Members
        v-if="!show && p.visibility === 'workspace_shared'"
        :project-id="p.id"
      />
    </div>
    <div class="empty" v-if="show && !archived.length">
      <Archive />暂无归档项目
    </div>
  </section>
  <section class="panel">
    <div class="head">
      <h2><FolderOpen />同步根目录</h2>
      <button
        class="outline"
        :disabled="storage.loading.value"
        @click="storage.load"
      >
        {{ storage.loading.value ? "加载中…" : "刷新" }}
      </button>
    </div>
    <p class="error" v-if="storage.error.value" role="alert">
      {{ storage.error.value }}<button @click="storage.load">重试</button>
    </p>
    <template v-if="storage.data.value">
      <p>
        本账号相对同步根：<code>{{ storage.data.value.sync_root }}/</code>
        <button
          class="outline"
          @click="copyPath(storage.data.value!.sync_root + '/')"
        >
          <ClipboardCopy />{{
            copied === storage.data.value.sync_root + "/"
              ? "已复制"
              : "复制相对路径"
          }}
        </button>
      </p>
      <p>
        复制的只是相对路径，需拼接在你的 MEMORA_DATA_DIR
        数据目录下使用。整库同步包含归档项目与 Agent
        项目的文件夹；外部新增的文件夹不会自动创建项目。
      </p>
      <p v-if="storage.data.value.sync_pending" class="error">
        存在待同步的登记变更，请在版本管理页完成同步后再次核对目录状态。
      </p>
      <div
        class="projectrow row wrap"
        v-for="p in storage.data.value.projects"
        :key="p.id"
      >
        <span class="avatar"
          ><FolderOpen v-if="p.directory_status === 'ready'" /><Archive v-else
        /></span>
        <div class="truncate">
          <b>{{ p.name }}</b>
          <small v-if="p.archived">已归档</small>
          <small v-if="statusLabel[p.directory_status]" class="error">{{
            statusLabel[p.directory_status]
          }}</small>
          <small v-else-if="!p.archived && p.registration === 'unregistered'"
            >待同步</small
          >
          <p>
            <code>{{ p.path }}</code>
          </p>
          <p class="error" v-if="p.hint">{{ p.hint }}</p>
        </div>
        <div class="spacer"></div>
        <button v-if="p.path" class="outline" @click="copyPath(p.path)">
          <ClipboardCopy />{{ copied === p.path ? "已复制" : "复制相对路径" }}
        </button>
      </div>
    </template>
    <p class="empty" v-else-if="!storage.error.value">正在读取存储信息…</p>
  </section>
</template>
