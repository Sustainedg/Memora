<script setup lang="ts">
import {
  Files,
  FolderKanban,
  Network,
  KeyRound,
  Clock3,
  FileText,
  ArrowRight,
  PenLine,
} from "@lucide/vue";
import { projects, availableProjects, current, go, choose } from "../state";
import { useResource } from "../api/resource";

type Overview = {
  projects: number;
  notes: number;
  links: number;
  credentials: number;
  recent: { project_id: string; path: string; modified: number }[];
};
const { data, error, load, loading } =
  useResource<Overview>("workspace/overview");
</script>
<template>
  <h1>知识空间统计</h1>
  <p>统计可用项目内的笔记与已解析链接。未撤销凭据包含已过期的凭据。</p>
  <p v-if="data && data.projects < projects.length" role="status">
    有 {{ projects.length - data.projects }} 个项目暂未计入统计。
    <button class="link" @click="go('projects')">检查项目目录</button>
  </p>
  <div v-if="error" role="alert" class="alert">
    {{ error }}<button @click="load">重试</button>
  </div>
  <div class="stats">
    <div
      v-for="s in [
        { icon: Files, label: '全部笔记', value: data?.notes },
        { icon: FolderKanban, label: '可用项目', value: data?.projects },
        { icon: Network, label: '知识链接', value: data?.links },
        { icon: KeyRound, label: '未撤销凭据', value: data?.credentials },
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
  <div class="pair">
    <section class="panel">
      <div class="head">
        <h2><Clock3 />最近更新</h2>
        <small>全部可用项目</small>
      </div>
      <p v-if="loading" class="empty">正在汇总笔记…</p>
      <button
        v-for="p in data?.recent"
        :key="p.project_id + '/' + p.path"
        class="file"
        @click="choose(p.project_id, p.path)"
      >
        <FileText />
        <div class="truncate">
          {{ p.path.replace(/\.md$/i, "") }}
          <p class="truncate">
            {{ projects.find((item) => item.id === p.project_id)?.name }}
          </p>
        </div>
        <small>{{
          new Date(p.modified).toLocaleDateString("zh-CN", {
            month: "short",
            day: "numeric",
          })
        }}</small>
      </button>
      <div class="empty" v-if="data && !data.notes">
        <PenLine />
        <h3>写下第一篇笔记</h3>
        <p>输入 [[笔记名称]] 连接已有笔记</p>
        <button class="outline" :disabled="!current" @click="go('notes', '')">
          开始记录
        </button>
      </div>
    </section>
    <section class="panel">
      <div class="head">
        <h2><FolderKanban />我的项目</h2>
        <button class="link" @click="go('projects')">
          全部项目 <ArrowRight />
        </button>
      </div>
      <button
        v-for="p in availableProjects.slice(0, 6)"
        :key="p.id"
        class="file"
        @click="choose(p.id)"
      >
        <span class="avatar">{{ p.name[0].toUpperCase() }}</span>
        <div class="truncate">
          {{ p.name }}
          <p>
            {{
              p.visibility === "agent_private"
                ? "Agent 私有"
                : p.visibility === "workspace_shared"
                  ? "工作区共享"
                  : "个人项目"
            }}
          </p>
        </div>
        <small>{{ p.is_default ? "默认" : "" }}</small><ArrowRight />
      </button>
    </section>
  </div>
</template>
<style scoped>
.pair > section {
  min-width: 0;
}
.file small {
  flex: none;
}
</style>
