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
import type {
  Project,
  ReassociationCandidate,
  ReassociationCandidates,
  WorkspaceStorage,
  WorkspaceStorageEntry,
  WorkspaceStorageTask,
} from "./api/contracts";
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
  renameError = ref(""),
  reassociateEntry = ref<WorkspaceStorageEntry | null>(null),
  reassociateCandidates = ref<ReassociationCandidate[]>([]),
  reassociateSelected = ref(""),
  reassociateLoading = ref(false),
  reassociatePending = ref(false),
  reassociateError = ref(""),
  taskPending = ref("");
let alive = true,
  renameKey = "",
  renameSignature = "",
  reassociateKey = "",
  reassociateSignature = "",
  reassociateSerial = 0,
  reassociateAbort: AbortController | undefined;
onBeforeUnmount(() => {
  alive = false;
  reassociateAbort?.abort();
});
const storage = useResource<WorkspaceStorage>(storageUrl);
const copied = ref("");
const reassociateOrigin = computed(() =>
  projects.value.find((item) => item.id === reassociateEntry.value?.id),
);
const reassociateExpiry = computed(() => {
  const candidate = reassociateCandidates.value[0];
  return candidate ? new Date(candidate.expires_at).toLocaleTimeString() : "";
});
function projectForStorage(p: WorkspaceStorageEntry) {
  return projects.value.find((item) => item.id === p.id);
}
const taskLabels: Record<string, string> = {
  rename: "改名任务",
  reassociate: "重新关联任务",
  prepared: "待恢复",
  directory_moved: "目录已移动，待完成",
  committed: "登记变更待同步",
  blocked: "已阻塞，请核实存储状态",
};
function taskLabel(task: WorkspaceStorageTask) {
  return `${taskLabels[task.operation] ?? "迁移任务"}：${
    taskLabels[task.stage] ?? task.stage
  }`;
}
async function retryTask(p: WorkspaceStorageEntry) {
  if (taskPending.value) return;
  taskPending.value = p.id;
  try {
    const result = await send<{ synced: boolean }>(
      projectsUrl + "/sync",
      "POST",
    );
    if (!alive || !projects.value.some((item) => item.id === p.id)) return;
    toast(
      result.synced
        ? "项目登记已同步"
        : "仍有未完成的迁移任务，请检查存储状态后再试",
    );
    await Promise.all([list(), refresh(), storage.load()]);
  } catch (e) {
    if (!alive || !projects.value.some((item) => item.id === p.id)) return;
    toast(e);
  } finally {
    if (alive) taskPending.value = "";
  }
}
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
function clearReassociation() {
  reassociateAbort?.abort();
  reassociateAbort = undefined;
  reassociateSerial += 1;
  reassociateEntry.value = null;
  reassociateCandidates.value = [];
  reassociateSelected.value = "";
  reassociateLoading.value = false;
  reassociateError.value = "";
  reassociateKey = "";
  reassociateSignature = "";
}
function closeReassociation() {
  if (!reassociatePending.value) clearReassociation();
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
  if (
    reassociateEntry.value &&
    !projects.value.some((item) => item.id === reassociateEntry.value?.id)
  ) {
    clearReassociation();
  }
});
async function loadReassociateCandidates(id: string) {
  reassociateAbort?.abort();
  const controller = new AbortController();
  reassociateAbort = controller;
  const serial = ++reassociateSerial;
  reassociateLoading.value = true;
  reassociateError.value = "";
  try {
    const data = await api<ReassociationCandidates>(
      projectsUrl + "/" + id + "/reassociation-candidates",
      { signal: controller.signal },
    );
    if (
      !alive ||
      controller.signal.aborted ||
      serial !== reassociateSerial ||
      reassociateEntry.value?.id !== id
    )
      return;
    reassociateCandidates.value = data.candidates;
    if (
      !data.candidates.some(
        (item) => item.candidate_id === reassociateSelected.value,
      )
    )
      reassociateSelected.value = "";
  } catch (e) {
    if (
      !alive ||
      controller.signal.aborted ||
      serial !== reassociateSerial ||
      reassociateEntry.value?.id !== id
    )
      return;
    reassociateCandidates.value = [];
    reassociateSelected.value = "";
    reassociateError.value = (e as Error).message;
  } finally {
    if (alive && serial === reassociateSerial) reassociateLoading.value = false;
  }
}
function openReassociation(entry: WorkspaceStorageEntry) {
  if (reassociatePending.value || reassociateLoading.value) return;
  if (!projectForStorage(entry)) {
    toast("项目列表尚未就绪，请先刷新项目");
    return;
  }
  reassociateAbort?.abort();
  reassociateEntry.value = entry;
  reassociateCandidates.value = [];
  reassociateSelected.value = "";
  reassociateError.value = "";
  reassociateKey = "";
  reassociateSignature = "";
  void loadReassociateCandidates(entry.id);
}
function reloadReassociateCandidates() {
  const entry = reassociateEntry.value;
  if (!entry || reassociatePending.value || reassociateLoading.value) return;
  reassociateSelected.value = "";
  reassociateKey = "";
  reassociateSignature = "";
  void loadReassociateCandidates(entry.id);
}
async function reassociate() {
  const entry = reassociateEntry.value;
  const origin = reassociateOrigin.value;
  const selected = reassociateCandidates.value.find(
    (item) => item.candidate_id === reassociateSelected.value,
  );
  if (reassociatePending.value || reassociateLoading.value || !entry) return;
  if (!origin || !selected) {
    reassociateError.value = "请选择要重新关联的候选目录";
    return;
  }
  // Revision changes when a committed task is retried or the project list is
  // refreshed; keeping it out of the signature preserves the original request
  // id for the same public project/candidate pair.
  const signature = JSON.stringify([origin.id, selected.candidate_id]);
  if (signature !== reassociateSignature) {
    reassociateSignature = signature;
    reassociateKey = requestKey();
  }
  const requestId = reassociateKey;
  reassociatePending.value = true;
  reassociateError.value = "";
  try {
    await send<Project>(
      projectsUrl + "/" + origin.id + "/reassociate",
      "POST",
      {
        candidate_id: selected.candidate_id,
        expected_version: origin.revision,
        request_id: requestId,
      },
    );
    if (!alive || !projects.value.some((item) => item.id === origin.id)) return;
    clearReassociation();
    toast("已重新关联项目目录");
    await Promise.all([refresh(), storage.load()]);
  } catch (e) {
    if (!alive || !projects.value.some((item) => item.id === origin.id)) return;
    if ((e as { status?: number }).status === 409) {
      reassociateCandidates.value = [];
      reassociateSelected.value = "";
      reassociateKey = "";
      reassociateSignature = "";
    }
    reassociateError.value = (e as Error).message;
    toast(e);
  } finally {
    if (alive) reassociatePending.value = false;
  }
}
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
        <small v-if="p.available === false">暂不可用</small>
        <small v-if="p.visibility === 'agent_private'">Agent 私有</small>
        <small v-if="p.visibility === 'workspace_shared'">共享项目</small
        ><small v-if="p.is_default">默认</small>
        <p>
          {{ new Date(p.created_at).toLocaleDateString() }} 创建
          {{ current?.id === p.id ? " · 当前项目" : "" }}
        </p>
        <p v-if="p.available === false">
          请检查下方的同步根目录。外部改名可尝试重新关联，确认已删除的项目可归档。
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
          v-if="!p.is_default && p.available !== false"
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
        ><button
          class="outline"
          :disabled="p.available === false"
          @click="choose(p.id)"
        >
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
        @click="
          storage.load();
          refresh();
        "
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
          <small v-if="p.task" class="error">{{ taskLabel(p.task) }}</small>
          <p>
            <code>{{ p.path }}</code>
          </p>
          <p class="error" v-if="p.hint">{{ p.hint }}</p>
        </div>
        <div class="spacer"></div>
        <button
          v-if="!p.archived && p.task?.retryable"
          class="outline"
          :disabled="
            Boolean(taskPending) || reassociatePending || reassociateLoading
          "
          @click="retryTask(p)"
        >
          <RotateCcw />重试同步
        </button>
        <button
          v-if="
            !p.archived &&
            (p.directory_status === 'missing' ||
              p.directory_status === 'conflict') &&
            projectForStorage(p)
          "
          class="outline"
          :disabled="
            Boolean(taskPending) || reassociatePending || reassociateLoading
          "
          @click="openReassociation(p)"
        >
          <FolderOpen />重新关联
        </button>
        <button v-if="p.path" class="outline" @click="copyPath(p.path)">
          <ClipboardCopy />{{ copied === p.path ? "已复制" : "复制相对路径" }}
        </button>
      </div>
      <form
        v-if="reassociateEntry"
        class="panel reassociate"
        @submit.prevent="reassociate"
      >
        <div class="head">
          <h2><FolderOpen />重新关联原项目</h2>
          <button
            type="button"
            class="outline"
            :disabled="reassociatePending"
            @click="closeReassociation"
          >
            取消
          </button>
        </div>
        <p>
          原项目<b>「{{ reassociateEntry.name }}」</b>，相对目录：<code>{{
            reassociateEntry.path
          }}</code>
        </p>
        <p>
          请确认这是同一原项目，并选择它此前使用的目录。候选仅用于核验此前保存的文件证据，有效期
          5 分钟；系统不会按相似名称匹配或自动认领。
        </p>
        <p v-if="reassociateLoading">正在查找候选目录…</p>
        <template v-else>
          <label
            v-for="candidate in reassociateCandidates"
            :key="candidate.candidate_id"
            class="row"
          >
            <input
              v-model="reassociateSelected"
              type="radio"
              name="reassociation-candidate"
              :value="candidate.candidate_id"
              :disabled="reassociatePending"
              :aria-label="'候选目录 ' + candidate.name"
            />
            <span>{{ candidate.name }}</span>
          </label>
          <p v-if="!reassociateCandidates.length">
            未找到与原项目此前保存证据一致的候选目录。请先离线恢复原目录及其中的原始文件，再刷新核对；系统不会自动认领未知目录或相似名称。
          </p>
          <p v-else>候选有效期至 {{ reassociateExpiry }}，过期后需重新查找。</p>
        </template>
        <p v-if="reassociateError" class="error" role="alert">
          {{ reassociateError }}
        </p>
        <div class="row">
          <button
            type="submit"
            class="primary"
            :disabled="
              reassociatePending ||
              reassociateLoading ||
              !reassociateCandidates.length ||
              !reassociateSelected
            "
          >
            确认重新关联
          </button>
          <button
            v-if="!reassociateLoading"
            type="button"
            class="outline"
            :disabled="reassociatePending"
            @click="reloadReassociateCandidates"
          >
            重新查找候选
          </button>
        </div>
      </form>
    </template>
    <p class="empty" v-else-if="!storage.error.value">正在读取存储信息…</p>
  </section>
</template>
