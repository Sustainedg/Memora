<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, computed } from "vue";
import { CircleCheck, LoaderCircle, TriangleAlert } from "@lucide/vue";
import {
  installation as job,
  installing,
  pollingError,
  poll,
} from "./installation";
const stages: Record<string, string> = {
  checking: "核对可用版本",
  stopping: "停止旧引擎进程",
  environment: "准备独立 Python 环境",
  resolving: "解析依赖",
  preparing: "准备安装包",
  installing: "写入安装文件",
  verifying: "校验安装版本",
};
const failures: Record<string, string> = {
  process_failed: "安装命令执行失败，请检查网络、磁盘空间和 Python 环境。",
  disk: "磁盘空间不足。",
  permission: "无法写入引擎目录，请检查权限或文件占用。",
  incompatible: "当前 Python 环境或软件源找不到兼容的包。",
  network: "下载依赖时网络连接失败。",
  timeout: "安装超时，请检查网络后重试。",
  index_offline: "无法获取发布列表，请稍后重试。",
  invalid_version: "目标版本不可用，请重新检查更新。",
  verification_failed: "安装完成后的版本校验失败。",
};
const now = ref(Date.now());
let timer: number;
onMounted(() => {
  timer = window.setInterval(() => (now.value = Date.now()), 1000);
});
onBeforeUnmount(() => window.clearInterval(timer));
const elapsed = computed(() => {
  if (!job.value) return "";
  const seconds = Math.max(
    0,
    Math.floor(
      ((job.value.finished_at ? Date.parse(job.value.finished_at) : now.value) -
        Date.parse(job.value.started_at)) /
        1000,
    ),
  );
  return Math.floor(seconds / 60) + " 分 " + (seconds % 60) + " 秒";
});
const latest = computed(() => job.value?.events.at(-1));
</script>
<template>
  <div class="alert" v-if="pollingError" role="alert">
    暂时无法获取安装状态，正在重连。<button @click="poll">立即重试</button>
  </div>
  <section class="job" v-if="job" :class="job.status">
    <div class="row wrap" role="status">
      <LoaderCircle v-if="installing" class="spin" /><CircleCheck
        v-else-if="job.status === 'succeeded'"
      /><TriangleAlert v-else />
      <b
        >{{
          installing
            ? "安装进行中"
            : job.status === "succeeded"
              ? "上次安装成功"
              : job.status === "interrupted"
                ? "安装已中断"
                : "安装失败"
        }}
        · {{ job.version || job.target || "最新稳定版" }}</b
      >
      <div class="spacer"></div>
      <small
        >{{ new Date(job.started_at).toLocaleString() }} · {{ elapsed }}</small
      >
    </div>
    <template v-if="installing">
      <progress
        v-if="latest?.total"
        aria-label="安装包写入进度"
        :max="latest.total"
        :value="latest.completed"
      ></progress>
      <progress v-else aria-label="引擎安装中"></progress>
      <div class="row wrap">
        <strong>{{
          latest ? stages[latest.stage] : "等待执行"
        }}</strong><code>{{ latest?.package }}</code>
        <span v-if="latest?.total"
          >已写入 {{ latest.completed }} / {{ latest.total }} 个包</span
        >
      </div>
      <p>
        安装在服务器后台进行，可刷新或离开此页。期间仍可编辑本地笔记。
      </p></template
    >
    <p v-if="job.status === 'failed'">
      {{ failures[job.error || ""] || "安装任务异常，请检查平台运行环境。" }}
      排除问题后可重新提交。
    </p>
    <p v-if="job.status === 'interrupted'">
      平台服务已重启，请核对本地版本后重新提交。
    </p>
    <details v-if="job.events.length">
      <summary>最近的安装事件 · 共 {{ job.event_count }} 条</summary>
      <div
        class="event"
        v-for="(item, i) in job.events.slice().reverse()"
        :key="i"
      >
        <small>{{ new Date(item.at).toLocaleTimeString() }}</small>{{
          stages[item.stage]
        }}
        <code>{{ item.package }}</code>
        <small v-if="item.total">{{ item.completed }} / {{ item.total }}</small>
      </div>
    </details>
  </section>
</template>
<style scoped>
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
code {
  overflow-wrap: anywhere;
  min-width: 0;
}
</style>
