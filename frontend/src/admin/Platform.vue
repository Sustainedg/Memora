<script setup lang="ts">
import { computed, watch } from "vue";
import {
  Users,
  Layers,
  FolderKanban,
  Files,
  RefreshCw,
  Boxes,
} from "@lucide/vue";
import { size } from "../api/client";
import { useResource } from "../api/resource";
import { installation, poll } from "../installation";
import { environmentStatusLabel } from "../engineStatus";
import InstallProgress from "../InstallProgress.vue";

type Environment = {
  status: string;
  bundled: boolean;
  legacy: boolean;
  environment_id: string | null;
  version: string | null;
  installed: boolean;
  warning: string | null;
  pinned_version: string;
  pointer_version: string | null;
  sync_required: boolean;
  version_incompatible: boolean;
};
type BasicMemory = {
  installed: boolean;
  version: string | null;
  latest_version: string | null;
  versions: string[];
  update_available: boolean;
  selection_error: string | null;
  pinned_version: string;
  sync_required: boolean;
  environment: Environment;
  maintenance: boolean;
  job_id: string | null;
  job_status: string | null;
};
type Platform = {
  users: number;
  workspaces: number;
  projects: number;
  unavailable_projects: number;
  notes: number;
  storage_bytes: number;
  vectors: { ready: number | null; total: number | null; available: boolean };
  basic_memory: BasicMemory;
};

const { data, error, loading, load } = useResource<Platform>("admin/overview");
const basic = computed(() => data.value?.basic_memory);
const environment = computed(() => basic.value?.environment);
const job = computed(() => installation.value);
const taskId = computed(() => job.value?.id || basic.value?.job_id || "");
const taskStatus = computed(
  () => job.value?.status || basic.value?.job_status || "",
);
const hasPointerIssue = computed(
  () =>
    !!basic.value?.selection_error ||
    environment.value?.status === "invalid_pointer" ||
    environment.value?.status === "invalid_environment",
);
const isBlocked = computed(
  () => hasPointerIssue.value || taskStatus.value === "maintenance_blocked",
);
const isLiveMaintenance = computed(
  () =>
    !isBlocked.value &&
    !!basic.value?.maintenance &&
    taskStatus.value === "running",
);
const isUnknownMaintenance = computed(
  () =>
    !isBlocked.value &&
    !!basic.value?.maintenance &&
    taskStatus.value !== "running",
);
const needsSync = computed(
  () =>
    !!basic.value &&
    basic.value.sync_required &&
    !basic.value.environment?.version_incompatible &&
    !isBlocked.value &&
    !isUnknownMaintenance.value &&
    taskStatus.value !== "running",
);
const sourceLabel = computed(() => {
  const current = environment.value;
  if (!current) return "未知状态";
  if (current.status === "bundled") return "内置引擎";
  if (current.status === "active") return "受管环境";
  if (current.status === "legacy") return "兼容环境";
  return environmentStatusLabel(current.status);
});
const warnings = computed(() => {
  const list = new Set<string>();
  if (basic.value?.selection_error)
    list.add(
      "活动引擎指针损坏或指向无效环境，已拒绝启动引擎，请保留恢复现场并联系部署维护人员。",
    );
  if (environment.value?.warning) list.add(environment.value.warning);
  if (isLiveMaintenance.value)
    list.add(
      "引擎切换维护窗口中：正在验证新版本，写入已短暂暂停，请等待任务完成。",
    );
  return [...list];
});
watch(
  () => installation.value?.status,
  (next, previous) => {
    if (previous === "running" && next && next !== "running") {
      void load();
    }
  },
);

void poll();
</script>
<template>
  <div class="row wrap">
    <h1>平台概览</h1>
    <div class="spacer"></div>
    <button class="outline" :disabled="loading" @click="load">
      <RefreshCw :class="{ spin: loading }" />刷新
    </button>
  </div>
  <p>汇总全部工作区的使用情况。个人笔记和项目详情仅在所属知识空间中可见。</p>
  <p v-if="data?.unavailable_projects" role="status">
    {{ data.unavailable_projects }}
    个项目暂不可用，笔记数和存储占用仅统计可用项目。
  </p>
  <div v-if="error" class="alert" role="alert">
    {{ error }}<button @click="load">重试</button>
  </div>
  <div class="stats">
    <div
      v-for="s in [
        { label: '注册用户', icon: Users, value: data?.users },
        { label: '工作区', icon: Layers, value: data?.workspaces },
        { label: '活动项目', icon: FolderKanban, value: data?.projects },
        { label: '笔记总数', icon: Files, value: data?.notes },
      ]"
      :key="s.label"
    >
      <span><component :is="s.icon" /></span>
      <div>
        <p>{{ s.label }}</p>
        <strong>{{ s.value ?? "—" }}</strong>
      </div>
    </div>
  </div>
  <section class="panel block">
    <div class="head">
      <h2><Boxes />Basic Memory</h2>
    </div>
    <div v-for="warning in warnings" :key="warning" class="alert" role="alert">
      {{ warning }}
    </div>
    <div v-if="basic" class="row spread wrap">
      <div>
        当前版本<strong>{{
          basic.version || (environment?.pointer_version ? "不可用" : "未安装")
        }}</strong>
      </div>
      <div
        v-if="
          environment?.pointer_version &&
          environment.pointer_version !== basic.version
        "
      >
        指针记录版本<strong>{{ environment.pointer_version }}</strong>
      </div>
      <div>
        平台锁定版本<strong>{{ basic.pinned_version }}</strong>
      </div>
      <div>
        环境来源<strong>{{ sourceLabel }}</strong>
      </div>
      <div>
        存储占用<strong>{{ size(data?.storage_bytes || 0) }}</strong>
      </div>
      <div>
        向量就绪<strong>{{
          data?.vectors.available
            ? `${data.vectors.ready} / ${data.vectors.total}`
            : "未知"
        }}</strong>
      </div>
    </div>
    <p v-if="needsSync" role="status">
      当前引擎需要同步至平台锁定版本
      <strong>{{
        basic?.pinned_version
      }}</strong>，但后台不再提供同步、重试或取消操作；请联系部署维护人员。
    </p>
    <p v-if="isBlocked" role="alert">
      引擎处于阻断状态：请保留恢复现场（当前指针、恢复点和候选环境），核对下方具体原因后联系部署维护人员，不要自动覆盖或删除现场。
    </p>
    <p v-else-if="isUnknownMaintenance" role="alert">
      当前处于维护状态且任务结果暂不可判定：写入已受限，请保留现场并只读核实状态，联系部署维护人员处理，不要擅自判定恢复成功或重试。
    </p>
    <p v-if="taskId" role="status">
      最近任务<code>{{ taskId }}</code>
      <span v-if="taskStatus"> · {{ taskStatus }}</span>
    </p>
    <InstallProgress />
  </section>
</template>
