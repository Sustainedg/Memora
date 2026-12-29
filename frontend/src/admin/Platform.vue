<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  Users,
  Layers,
  FolderKanban,
  Files,
  RefreshCw,
  Boxes,
  Play,
  X,
} from "@lucide/vue";
import { size } from "../api/client";
import { useResource } from "../api/resource";
import {
  cancelling,
  cancelInstallation,
  installing,
  installation,
  poll,
  pollingError,
  submitting,
  submitSync,
} from "../installation";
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
  sync_required: boolean;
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
const actionError = ref("");
const basic = computed(() => data.value?.basic_memory);
const environment = computed(() => basic.value?.environment);
const job = computed(() => installation.value);
const running = computed(() => job.value?.status === "running");
const abnormal = computed(
  () =>
    !!job.value &&
    ["failed", "interrupted", "rolled_back", "maintenance_blocked"].includes(
      job.value.status,
    ),
);
const blocked = computed(() => {
  const current = basic.value;
  const env = environment.value;
  return (
    !!current?.maintenance ||
    !!current?.selection_error ||
    env?.status === "invalid_pointer" ||
    env?.status === "invalid_environment" ||
    job.value?.status === "maintenance_blocked"
  );
});
const needsSync = computed(
  () => !!basic.value && (basic.value.sync_required || !basic.value.version),
);
const canSync = computed(
  () =>
    needsSync.value &&
    !running.value &&
    !blocked.value &&
    !submitting.value &&
    !installing.value,
);
const syncLabel = computed(() =>
  abnormal.value && job.value?.status !== "maintenance_blocked"
    ? "重试同步"
    : "立即同步引擎",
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
      "活动引擎指针损坏或指向无效环境，已拒绝启动引擎，请检查后切换版本。",
    );
  if (environment.value?.warning) list.add(environment.value.warning);
  if (basic.value?.maintenance)
    list.add("引擎切换维护窗口中：暂停与恢复点快照不一致的写入。");
  return [...list];
});
const cancelable = computed(
  () =>
    running.value &&
    (job.value?.stage === "queued" ||
      job.value?.stage === "candidate_install") &&
    !job.value?.maintenance,
);
const syncDisabled = computed(
  () => submitting.value || installing.value || pollingError.value,
);

watch(
  () => installation.value?.status,
  (next, previous) => {
    if (previous === "running" && next && next !== "running") {
      void load();
    }
  },
);

async function sync() {
  if (!canSync.value || syncDisabled.value) return;
  actionError.value = "";
  try {
    await submitSync(!!basic.value?.version);
  } catch (e) {
    actionError.value = (e as Error).message;
  }
}

async function cancel() {
  if (!cancelable.value || cancelling.value) return;
  if (
    !confirm(
      "将取消正在进行的引擎安装任务，已清理未激活的候选环境，可随时重新提交。继续吗？",
    )
  )
    return;
  actionError.value = "";
  try {
    await cancelInstallation();
  } catch (e) {
    actionError.value = (e as Error).message;
  }
}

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
        当前版本<strong>{{ basic.version || "未安装" }}</strong>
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
    <p v-if="basic && (basic.sync_required || !basic.version)" role="status">
      需同步至平台锁定版本 <strong>{{ basic.pinned_version }}</strong>
    </p>
    <div v-if="canSync" class="row wrap">
      <button class="primary" :disabled="syncDisabled" @click="sync">
        <Play />{{ submitting ? "正在提交…" : syncLabel }}
      </button>
    </div>
    <div v-if="cancelable" class="row wrap">
      <button class="outline" :disabled="cancelling" @click="cancel">
        <X />{{ cancelling ? "正在取消…" : "取消" }}
      </button>
    </div>
    <p v-if="actionError" class="alert" role="alert">{{ actionError }}</p>
    <InstallProgress />
  </section>
</template>
