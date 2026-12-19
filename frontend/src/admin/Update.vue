<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import {
  CircleCheck,
  Download,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  TriangleAlert,
} from "@lucide/vue";
import { api, size } from "../api/client";
import {
  pollingError,
  submitInstall,
  submitRestart,
  submitRollback,
  updateJob,
  updating,
  submitting,
  type Check,
  type Overview,
} from "../updates";

const overview = ref<Overview>();
const release = ref<Check>();
const loading = ref(false);
const error = ref("");
const target = ref("");
const rollback = ref("");

const blocked = computed(() => updating.value || submitting.value);
const installed = computed(() => overview.value?.installed ?? []);
const rollbackOptions = computed(() =>
  installed.value.filter((version) => version !== overview.value?.version),
);
const stage = computed(() => updateJob.value?.stages.at(-1)?.message ?? "");
const notes = computed(() => release.value?.release?.notes ?? "");

async function load() {
  try {
    overview.value = await api<Overview>("admin/update");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function look() {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    release.value = await api<Check>("admin/update/check");
    target.value = release.value.latest ?? "";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
watch(
  () => updateJob.value?.status,
  (status) => {
    if (status && status !== "running") void load();
  },
);
onMounted(async () => {
  await load();
  await look();
});
async function run(action: () => Promise<unknown>) {
  if (blocked.value) return;
  error.value = "";
  try {
    await action();
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function install() {
  if (!target.value) return;
  if (!confirm(`将升级平台到 ${target.value}，平台会自动重启。继续？`)) return;
  await run(() => submitInstall(target.value));
}
async function back() {
  if (!rollback.value) return;
  if (!confirm(`将回滚到 ${rollback.value}，平台会自动重启。继续？`)) return;
  await run(() => submitRollback(rollback.value));
}
async function restart() {
  if (!confirm("将重启平台服务，正在使用的页面会短暂断开。继续？")) return;
  await run(() => submitRestart());
}
</script>
<template>
  <h1>平台升级</h1>
  <p>
    平台升级在服务器后台完成：下载新版本、校验签名、升级数据库结构后原地重启，笔记与账号数据保持不变。
  </p>
  <div v-if="error" class="alert" role="alert">
    {{ error }}<button @click="load">重试</button>
  </div>
  <div v-if="pollingError" class="alert" role="alert">
    暂时无法获取升级状态，正在重连。<button @click="load">立即重试</button>
  </div>
  <section class="panel block">
    <div class="head">
      <h2><Download />平台版本</h2>
      <button class="outline" :disabled="loading || blocked" @click="look">
        <RefreshCw :class="{ spin: loading }" />检查更新
      </button>
    </div>
    <div class="row wrap spread">
      <div>
        当前版本<strong>{{ overview?.version || "查询中" }}</strong>
      </div>
      <div>
        最新版本<strong>{{
          release?.latest || (loading ? "查询中" : "暂不可用")
        }}</strong>
      </div>
      <div>
        已安装版本<strong>{{ installed.length }} 个</strong>
      </div>
    </div>
    <p v-if="release?.release">
      {{ release.release.title }} · {{ release.release.published_at }} ·
      {{ size(release.release.asset_size) }}
    </p>
    <details v-if="notes">
      <summary>更新说明</summary>
      <p class="notes">{{ notes }}</p>
    </details>
    <div class="row wrap">
      <button
        class="primary"
        :disabled="!target || blocked || loading"
        @click="install"
      >
        <Download />{{
          updating ? "升级中" : "升级到 " + (target || "最新版本")
        }}
      </button>
      <button class="outline" :disabled="blocked" @click="restart">
        <RotateCcw />重启平台
      </button>
    </div>
  </section>
  <section class="panel block">
    <div class="head">
      <h2><RotateCcw />版本回滚</h2>
    </div>
    <p>
      服务器保留最近的几个版本，出现问题时可以切回旧版本，数据目录不受影响。
    </p>
    <div class="row wrap">
      <select v-model="rollback" :disabled="blocked || !rollbackOptions.length">
        <option value="" disabled>选择要回滚的版本</option>
        <option
          v-for="version in rollbackOptions"
          :key="version"
          :value="version"
        >
          {{ version }}
        </option>
      </select>
      <button class="outline" :disabled="!rollback || blocked" @click="back">
        <RotateCcw />回滚
      </button>
    </div>
    <p v-if="!rollbackOptions.length">暂无可回滚的历史版本。</p>
  </section>
  <section v-if="updateJob" class="job" :class="updateJob.status">
    <div class="row wrap" role="status">
      <LoaderCircle v-if="updating" class="spin" /><CircleCheck
        v-else-if="updateJob.status === 'succeeded'"
      /><TriangleAlert v-else />
      <b
        >{{
          updating
            ? "升级进行中"
            : updateJob.status === "succeeded"
              ? "升级完成，平台正在重启"
              : updateJob.status === "interrupted"
                ? "升级已中断"
                : "升级失败"
        }}
        · {{ updateJob.version || updateJob.target || "最新版本" }}</b
      >
      <div class="spacer"></div>
      <small>{{ new Date(updateJob.started_at).toLocaleString() }}</small>
    </div>
    <template v-if="updating">
      <progress aria-label="平台升级中"></progress>
      <div class="row wrap">
        <strong>{{ stage || "等待执行" }}</strong>
      </div>
      <p>升级在服务器后台进行，期间平台会短暂重启，本页会自动恢复。</p>
    </template>
    <p v-if="updateJob.status === 'failed'">
      {{ updateJob.error || "升级失败，请检查平台日志后重试。" }}
    </p>
    <p v-if="updateJob.status === 'interrupted'">
      平台服务已重启，请重新检查更新。
    </p>
    <details v-if="updateJob.stages.length">
      <summary>升级步骤</summary>
      <div
        class="event"
        v-for="(item, i) in updateJob.stages.slice().reverse()"
        :key="i"
      >
        <small>{{ new Date(item.at).toLocaleTimeString() }}</small>{{
          item.message
        }}
      </div>
    </details>
  </section>
</template>
<style scoped>
select {
  min-width: 200px;
  color: #203730;
  background: white;
}
.notes {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.job {
  margin: 10px 0 20px;
  background: #f1f8f4;
  border: 1px solid #dcebe2;
  color: #215e49;
  border-radius: 12px;
  padding: 17px 19px;
  overflow-wrap: anywhere;
}
.job.failed,
.job.interrupted {
  background: #fff8ed;
  border-color: #efdec2;
  color: #915411;
}
.job progress {
  display: block;
  width: 100%;
  accent-color: var(--green);
  height: 9px;
  margin: 13px 0;
}
.job p,
.job details {
  margin-top: 8px;
  font-size: 13px;
}
.job summary {
  cursor: pointer;
}
.event {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  padding: 7px 0;
  border-top: 1px solid #20373010;
}
</style>
