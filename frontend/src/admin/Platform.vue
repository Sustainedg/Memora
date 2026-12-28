<script setup lang="ts">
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
import { go } from "../state";
import InstallProgress from "../InstallProgress.vue";
type Platform = {
  users: number;
  workspaces: number;
  projects: number;
  unavailable_projects: number;
  notes: number;
  storage_bytes: number;
  vectors: { ready: number | null; total: number | null; available: boolean };
  basic_memory: { version: string | null };
};
const { data, error, loading, load } = useResource<Platform>("admin/overview");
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
      <button class="link" @click="go('versions')">引擎管理 →</button>
    </div>
    <div v-if="data" class="row spread wrap">
      <div>
        当前版本<strong>{{ data.basic_memory.version || "未安装" }}</strong>
      </div>
      <div>
        存储占用<strong>{{ size(data.storage_bytes) }}</strong>
      </div>
      <div>
        向量就绪<strong>{{
          data.vectors.available
            ? `${data.vectors.ready} / ${data.vectors.total}`
            : "未知"
        }}</strong>
      </div>
    </div>
    <InstallProgress />
  </section>
</template>
