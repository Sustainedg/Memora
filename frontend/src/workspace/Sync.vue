<script setup lang="ts">
import { watch, ref, onBeforeUnmount, computed, onMounted } from "vue";
import { api, send, projectsUrl, size } from "../api/client";
import type { EmbeddingSettings } from "../api/contracts";
import { jobErrors, useVectorJob, stages } from "../vectorJob";
import { summary, refresh, toast, go, user } from "../state";
import { installing } from "../installation";

const operation = ref(""),
  error = ref("");
const { snapshot, busy, error: pollError, submit, reload } = useVectorJob();
const job = computed(() => snapshot.value?.job);
const model = ref<EmbeddingSettings>();
const account = user.value?.id;
const disabled = computed(
  () => !!operation.value || installing.value || busy.value,
);
let alive = true;
onBeforeUnmount(() => (alive = false));
async function loadModel() {
  try {
    const value = await api<EmbeddingSettings>("setup/embedding");
    if (alive && account === user.value?.id) model.value = value;
  } catch {
    if (alive) error.value = "无法读取模型设置，请刷新重试";
  }
}
onMounted(loadModel);
watch(
  () => job.value?.settings_applied,
  (applied) => {
    if (applied) void loadModel();
  },
);
async function run(action: "sync" | "restart" | "full" | "repair") {
  if (disabled.value) return;
  const restart = action === "restart";
  const vector = action === "full" || action === "repair";
  if (restart && !confirm("重启当前工作区引擎？正在进行的请求可能中断。"))
    return;
  if (
    vector &&
    !confirm(
      `${action === "full" ? "全部重建" : "增量补齐"}将处理当前工作区所有活动项目（含 Agent 私有项目），暂时停止索引搜索。远程模型会收到笔记内容，可能产生费用。继续吗？`,
    )
  )
    return;
  error.value = "";
  operation.value = vector ? "正在提交…" : restart ? "正在重启…" : "正在同步…";
  try {
    if (vector) {
      await submit(action === "full");
      return;
    }
    const ok = restart
      ? (await send<{ running: boolean }>("workspace/runtime/restart", "POST"))
          .running
      : (await send<{ synced: boolean }>(projectsUrl + "/sync", "POST")).synced;
    if (!alive || account !== user.value?.id) return;
    if (!ok) error.value = "服务暂不可用，本地笔记仍可使用。";
    else toast(restart ? "工作区引擎已重启" : "项目已同步");
    await refresh();
    if (alive) reload();
  } catch (e) {
    if (alive && account === user.value?.id) error.value = (e as Error).message;
  } finally {
    operation.value = "";
  }
}
</script>
<template>
  <h1>知识库与索引</h1>
  <p>项目登记和向量生成分别运行。引擎运行时会自动重试待登记的项目。</p>
  <p role="status">{{ operation }}</p>
  <p class="error" role="alert" v-if="error || pollError">
    {{ error || pollError }}
  </p>
  <section class="panel block">
    <h2>向量索引</h2>
    <p v-if="model">
      {{ model.model }} ·
      {{ model.dimensions || (model.provider === "fastembed" ? 384 : 1536) }} 维
      · {{ model.provider }}
    </p>
    <template v-if="snapshot && summary">
      <p>
        {{ summary.project.name }} · 存储 {{ size(summary.storage_bytes) }} ·
        <template v-if="snapshot.vectors.available">
          向量就绪 {{ snapshot.vectors.ready }} /
          {{ snapshot.vectors.total }} 个文本分块
        </template>
        <template v-else>向量统计暂不可用，请先同步项目登记。</template>
      </p>
      <progress
        v-if="snapshot.vectors.available && snapshot.vectors.total"
        :max="snapshot.vectors.total ?? 0"
        :value="snapshot.vectors.ready ?? 0"
      ></progress>
      <p v-if="snapshot.vectors.available && snapshot.vectors.pending">
        还有
        {{ snapshot.vectors.pending }}
        个分块未就绪。若进度没有变化，请补齐向量。
      </p>
      <p v-else-if="snapshot.vectors.available && !snapshot.vectors.total">
        尚未统计到向量分块。
      </p>
    </template>
    <div v-if="job" role="status">
      <p v-if="job.status === 'running'">
        {{ stages[job.stage] }} · 已完成 {{ job.completed }} /
        {{ job.total || "—" }} 个项目
      </p>
      <p v-else-if="job.status === 'interrupted'">
        上次任务已中断，请补齐剩余向量。
      </p>
      <p v-else-if="job.status === 'failed'" class="error">
        上次任务在「{{ stages[job.stage] }}」阶段失败。{{
          jobErrors[job.error || job.stage + "_failed"]
        }}
      </p>
      <p v-else>上次任务已完成，共 {{ job.completed }} 个项目。</p>
      <p v-if="job.recovery_failed" class="error">引擎恢复失败，请手动重启。</p>
    </div>
    <p>以下操作覆盖本工作区所有活动项目。补齐会跳过可复用的向量。</p>
    <div class="row wrap">
      <button
        class="primary"
        :disabled="disabled || !snapshot || !!pollError"
        @click="run('repair')"
      >
        补齐向量
      </button>
      <button
        :disabled="disabled || !snapshot || !!pollError"
        @click="run('full')"
      >
        全部重建
      </button>
      <button @click="go('settings')">模型设置与测试</button>
    </div>
  </section>
  <section class="panel block">
    <h2>
      {{
        !snapshot
          ? "正在检查项目登记"
          : snapshot.sync_pending
            ? "项目待同步"
            : "项目映射已确认"
      }}
    </h2>
    <p>
      {{
        installing
          ? "管理员正在更新引擎"
          : snapshot?.running
            ? "工作区引擎运行中"
            : "本地笔记可用，索引搜索需要工作区引擎。"
      }}
    </p>
    <div class="row wrap">
      <button :disabled="disabled" @click="run('sync')">立即同步</button>
      <button :disabled="disabled" @click="run('restart')">
        重启工作区引擎
      </button>
    </div>
  </section>
</template>
