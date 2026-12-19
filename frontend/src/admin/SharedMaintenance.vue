<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";

import { installing, submitting } from "../installation";
import { user, go } from "../state";
import { useVectorJob, stages, jobErrors } from "../vectorJob";

const { snapshot, busy, error, submit } = useVectorJob(true);
const job = computed(() => snapshot.value?.job);
const message = ref("");
const restarting = ref(false);
const disabled = computed(
  () =>
    !snapshot.value ||
    !!error.value ||
    busy.value ||
    restarting.value ||
    installing.value ||
    submitting.value,
);
const controller = new AbortController();
const account = user.value?.id;
onBeforeUnmount(() => controller.abort());
async function run(action: "restart" | "repair" | "full") {
  if (disabled.value) return;
  const restart = action === "restart";
  if (
    !confirm(
      restart
        ? "将重启全平台共享引擎，所有工作区的索引搜索可能中断。继续吗？"
        : (action === "full" ? "重建" : "补齐") +
            "所有工作区活动项目的向量，包括 Agent 私有项目。索引搜索将暂停，远程模型会收到笔记内容，可能产生费用。继续吗？",
    )
  )
    return;
  message.value = "";
  try {
    restarting.value = restart;
    await submit(action === "full", restart);
  } catch (e) {
    if (!controller.signal.aborted && account === user.value?.id)
      message.value = (e as Error).message;
  } finally {
    restarting.value = false;
  }
}
</script>
<template>
  <section class="panel block">
    <div class="row wrap spread">
      <h2>共享引擎</h2>
      <button @click="go('engineSettings')">配置模型与索引</button>
    </div>
    <p>所有工作区共用一个引擎。维护期间仍可读写本地笔记。</p>
    <p role="status">
      {{
        error ||
        (snapshot ? (snapshot.running ? "运行中" : "未运行") : "正在读取状态")
      }}
      {{ message }}
    </p>
    <p v-if="job" role="status">
      {{ job.operation === "restart" ? "共享引擎重启" : "索引任务" }} ·
      {{
        job.status === "running"
          ? stages[job.stage]
          : job.status === "succeeded"
            ? "已完成"
            : job.status === "interrupted"
              ? "已中断，请重新提交"
              : jobErrors[job.error || ""] || "失败，请检查配置"
      }}
      <span v-if="job.operation !== 'restart'"
        >· 已完成 {{ job.completed }} / {{ job.total || "—" }} 个项目</span
      >
      {{ job.recovery_failed ? "引擎恢复失败，请手动重启" : "" }}
    </p>
    <div class="row wrap">
      <button :disabled="disabled" @click="run('repair')">补齐向量</button>
      <button :disabled="disabled" @click="run('full')">全部重建</button>
      <button :disabled="disabled" @click="run('restart')">
        {{ restarting ? "正在重启…" : "重启共享引擎" }}
      </button>
    </div>
  </section>
</template>
