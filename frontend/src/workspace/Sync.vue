<script setup lang="ts">
import { ref, onBeforeUnmount } from "vue";
import { RefreshCw } from "@lucide/vue";
import { send, projectsUrl, size } from "../api/client";
import { summary, refresh, toast } from "../state";
import { installing } from "../installation";
const operation = ref(""),
  error = ref("");
let alive = true;
onBeforeUnmount(() => (alive = false));
async function run(restart: boolean) {
  if (operation.value || installing.value) return;
  if (restart && !confirm("重启当前工作区引擎？正在进行的请求可能中断。"))
    return;
  operation.value = restart ? "正在重启…" : "正在同步…";
  error.value = "";
  try {
    const ok = restart
      ? (await send<{ running: boolean }>("workspace/runtime/restart", "POST"))
          .running
      : (await send<{ synced: boolean }>(projectsUrl + "/sync", "POST")).synced;
    if (!alive) return;
    if (!ok) error.value = "服务暂不可用，请联系管理员。本地笔记仍可使用。";
    else toast(restart ? "工作区引擎已重启" : "项目已同步");
    await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    operation.value = "";
  }
}
</script>
<template>
  <h1>项目同步</h1>
  <p>仅影响你的工作区。同步会更新项目注册信息，索引由工作区引擎单独生成。</p>
  <section class="panel block">
    <h2>
      <RefreshCw />{{
        !summary
          ? "正在检查同步状态"
          : summary.sync_pending
            ? "待同步"
            : "项目映射已确认"
      }}
    </h2>
    <p>
      {{
        installing
          ? "管理员正在更新引擎"
          : summary?.runtime.running
            ? "工作区引擎运行中"
            : "本地笔记可用，索引搜索需要工作区引擎。"
      }}
    </p>
    <p v-if="summary">
      {{ summary.project.name }} · 存储 {{ size(summary.storage_bytes) }} ·
      向量就绪 {{ summary.vectors.ready }} / {{ summary.vectors.total }}
    </p>
    <div class="row wrap">
      <button
        class="primary"
        :disabled="!!operation || installing"
        @click="run(false)"
      >
        立即同步
      </button>
      <button
        class="outline"
        :disabled="!!operation || installing"
        @click="run(true)"
      >
        重启工作区引擎
      </button>
    </div>
    <p role="status">{{ operation }}</p>
    <p class="error" role="alert" v-if="error">{{ error }}</p>
  </section>
</template>
