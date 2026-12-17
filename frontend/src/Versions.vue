<script setup lang="ts">
import { onMounted, ref, onBeforeUnmount, watch, computed } from "vue";
import InstallProgress from "./InstallProgress.vue";
import {
  installing,
  installation,
  submitting,
  submitInstall,
  pollingError,
} from "./installation";
import { Boxes, RefreshCw, Download, History, Server } from "@lucide/vue";
import { api, send, projectsUrl, size } from "./api/client";
import { user, summary, go, refresh, toast } from "./state";
type Release = {
  installed: boolean;
  version: string | null;
  latest_version: string | null;
  versions: string[];
  update_available: boolean;
};
type Overview = {
  users: number;
  workspaces: number;
  notes: number;
  storage_bytes: number;
  vectors: { ready: number; total: number };
};
const release = ref<Release>(),
  overview = ref<Overview>(),
  target = ref(""),
  loading = ref(false),
  error = ref(""),
  operation = ref("");
let alive = true;
const local = ref<string | null>(),
  localError = ref(false);
const retry = computed(
  () =>
    installation.value?.status === "failed" ||
    installation.value?.status === "interrupted",
);
const blocked = computed(
  () => !!operation.value || installing.value || submitting.value,
);
let lookup = 0;
async function readLocal() {
  const ticket = ++lookup;
  try {
    const data = await api<Release>("installation/local");
    if (ticket === lookup) {
      local.value = data.version;
      localError.value = false;
    }
  } catch {
    if (ticket === lookup) localError.value = true;
  }
}
watch(installing, (active, was) => {
  if (!active && was) void readLocal();
});
onBeforeUnmount(() => (alive = false));
async function check() {
  if (loading.value) return;
  void readLocal();
  loading.value = true;
  error.value = "";
  try {
    release.value = await api<Release>("installation");
    const options = release.value.versions;
    const preferred =
      installation.value?.status === "running"
        ? installation.value.target
        : target.value;
    target.value =
      preferred && options.includes(preferred) ? preferred : options[0] || "";
    if (localError.value) {
      local.value = release.value.version;
      localError.value = false;
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
onMounted(() => {
  void check();
  if (user.value?.is_admin)
    api<Overview>("admin/overview")
      .then((data) => (overview.value = data))
      .catch(() => {
        if (alive) toast("平台汇总暂不可用，仍可管理引擎");
      });
});
async function restart() {
  if (
    !confirm("重启当前工作区的引擎以加载最新设置？正在进行的引擎请求可能中断。")
  )
    return;
  operation.value = "正在重启引擎…";
  error.value = "";
  try {
    const result = await send<{ running: boolean }>(
      "workspace/runtime/restart",
      "POST",
    );
    toast(result.running ? "引擎已重启" : "引擎未能启动，请检查运行日志");
    if (alive) await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    operation.value = "";
  }
}
async function run(sync: boolean) {
  if (
    !sync &&
    !confirm(
      "将为所有账户安装 Basic Memory " +
        target.value +
        "，运行中的引擎会停止。版本变更可能不兼容现有数据，请确认已备份。继续？",
    )
  )
    return;
  operation.value = sync ? "正在同步项目…" : "正在提交安装任务…";
  error.value = "";
  try {
    if (sync) {
      const result = await send<{ synced: boolean }>(
        projectsUrl + "/sync",
        "POST",
      );
      toast(
        result.synced ? "项目已同步" : "引擎尚未启动，请先安装或检查运行日志",
      );
    } else {
      await submitInstall(target.value, !!local.value);
      return;
    }
    if (alive) await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    operation.value = "";
  }
}
</script>
<template>
  <h1>版本管理</h1>
  <p>平台共用一个 Basic Memory 安装版本。每个工作区独立运行和同步。</p>
  <div v-if="error || operation" class="alert">{{ error || operation }}</div>
  <section class="panel block">
    <div class="head">
      <h2><Boxes />Basic Memory 引擎</h2>
      <button class="outline" @click="check" :disabled="loading || blocked">
        <RefreshCw :class="{ spin: loading }" />检查更新
      </button>
    </div>
    <div class="row wrap spread">
      <div>
        当前版本<strong>{{
          localError
            ? "读取失败"
            : local === undefined
              ? "查询中"
              : local || "未安装"
        }}</strong>
      </div>
      <div>
        最新版本<strong>{{
          release?.latest_version || (loading ? "查询中" : "暂不可用")
        }}</strong>
      </div>
      <div>
        工作区进程<strong>{{
          installing
            ? "安装中"
            : !summary
              ? "查询中"
              : summary.runtime.running
                ? "运行中"
                : "未运行"
        }}</strong>
      </div>
    </div>
    <InstallProgress />
    <p v-if="release && !release.versions.length">
      暂时无法获取 PyPI 版本列表，本地笔记仍可使用。
    </p>
    <div v-if="user?.is_admin" class="row wrap">
      <label for="release">目标版本</label>
      <select
        id="release"
        v-model="target"
        :disabled="loading || blocked || !release?.versions.length"
        aria-label="目标版本"
      >
        <option v-if="!release?.versions.length" value="" disabled>
          {{ loading ? "正在获取版本…" : "暂无可用版本" }}
        </option>
        <option v-for="v in release?.versions" :key="v" :value="v">
          {{ v }}{{ v === release?.latest_version ? " · 最新" : ""
          }}{{ v === local ? " · 已安装" : "" }}
        </option></select
      ><button
        class="primary"
        :disabled="
          !target ||
          (target === local && !retry) ||
          blocked ||
          loading ||
          local === undefined ||
          pollingError
        "
        @click="run(false)"
      >
        <Download />{{
          installing
            ? "安装中"
            : target === local && retry
              ? "重新安装"
              : target === local
                ? "当前版本"
                : local
                  ? "切换版本"
                  : "安装引擎"
        }}
      </button>
    </div>
    <p v-else-if="!user?.is_admin">仅平台管理员可以安装或切换引擎版本。</p>
  </section>
  <section class="panel block">
    <div class="head">
      <h2><RefreshCw />项目同步</h2>
      <div class="row wrap">
        <button v-if="local" :disabled="blocked" @click="restart">
          重启工作区引擎
        </button>
        <button class="outline" @click="run(true)" :disabled="blocked">
          立即同步
        </button>
      </div>
    </div>
    <p>
      {{
        summary?.sync_pending ? "待同步 · 本地文件可用" : "项目映射已确认"
      }}。同步会更新工作区的项目注册信息，索引进度请查看项目概览。
    </p>
  </section>
  <section class="panel block">
    <div class="head">
      <h2><History />笔记版本</h2>
      <button class="link" @click="go('notes')">打开笔记</button>
    </div>
    <p>
      在笔记阅读页查看版本历史。平台保留最近 30
      次编辑前的内容，恢复后可预览并再次保存。
    </p>
  </section>
  <section v-if="overview" class="panel block">
    <h2><Server />平台概览</h2>
    <div class="row wrap spread">
      <div>
        用户<strong>{{ overview.users }}</strong>
      </div>
      <div>
        工作区<strong>{{ overview.workspaces }}</strong>
      </div>
      <div>
        笔记<strong>{{ overview.notes }}</strong>
      </div>
      <div>
        存储<strong>{{ size(overview.storage_bytes) }}</strong>
      </div>
      <div>
        向量就绪<strong
          >{{ overview.vectors.ready }} / {{ overview.vectors.total }}</strong
        >
      </div>
    </div>
  </section>
</template>
<style scoped>
#release {
  min-width: 210px;
  max-width: 100%;
  color: #203730;
  background: white;
  flex-shrink: 0;
}
#release option {
  color: #203730;
  background: white;
}
</style>
