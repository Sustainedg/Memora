<script setup lang="ts">
import Members from "./Members.vue";
import Agents from "./Agents.vue";
import { ref, onMounted, onBeforeUnmount } from "vue";
import {
  FolderOpen,
  Plus,
  Archive,
  RotateCcw,
  Star,
  ArrowUpRight,
} from "@lucide/vue";
import type { Project } from "./api/contracts";
import { api, send, projectsUrl } from "./api/client";
import { projects, current, choose, refresh, toast } from "./state";
const archived = ref<Project[]>([]),
  shared = ref(false),
  name = ref(""),
  pending = ref(false),
  show = ref(false),
  error = ref("");
let alive = true;
onBeforeUnmount(() => (alive = false));
let key = "",
  last = "";
async function list() {
  try {
    archived.value = await api<Project[]>(projectsUrl + "/archived");
    error.value = "";
  } catch (e) {
    error.value = (e as Error).message;
  }
}
onMounted(list);
async function act(
  action: "create" | "archive" | "restore" | "default",
  p?: Project,
) {
  if (pending.value) return;
  if (
    action === "archive" &&
    !confirm(
      "归档「" +
        p?.name +
        "」？文件和版本历史将保留，共享项目的成员授权将全部撤销。",
    )
  )
    return;
  pending.value = true;
  try {
    if (action === "create") {
      const signature = JSON.stringify([name.value, shared.value]);
      if (last !== signature) {
        last = signature;
        key = Array.from(crypto.getRandomValues(new Uint8Array(18)), (b) =>
          b.toString(16).padStart(2, "0"),
        ).join("");
      }
      const created = await send<Project>(projectsUrl, "POST", {
        name: name.value,
        shared: shared.value,
        request_id: key,
      });
      if (!alive) return;
      shared.value = false;
      name.value = "";
      last = "";
      toast("已创建项目");
      await choose(created.id);
      return;
    }
    const suffix = action === "archive" ? "" : "/" + action;
    await send(
      projectsUrl + "/" + p!.id + suffix,
      action === "archive" ? "DELETE" : action === "default" ? "PUT" : "POST",
    );
    if (!alive) return;
    toast(
      action === "archive"
        ? "项目已归档"
        : action === "restore"
          ? "已恢复项目"
          : "已更新默认项目",
    );
    await Promise.all([list(), refresh()]);
  } catch (e) {
    toast(e);
  } finally {
    pending.value = false;
  }
}
</script>
<template>
  <h1>项目管理</h1>
  <p>每个项目单独保存笔记和图谱。切换项目不会改变默认项目。</p>
  <form class="panel row create" @submit.prevent="act('create')">
    <input
      v-model.trim="name"
      maxlength="64"
      required
      placeholder="输入新项目名称"
    /><select v-model="shared" aria-label="项目类型" :disabled="pending">
      <option :value="false">个人私有</option>
      <option :value="true">共享项目（初始无成员）</option></select
    ><button class="primary" :disabled="pending || !name">
      <Plus />创建项目
    </button>
  </form>
  <div class="tabs">
    <button :class="{ active: !show }" @click="show = false">
      使用中 {{ projects.length }}</button
    ><button :class="{ active: show }" @click="show = true">
      已归档 {{ archived.length }}
    </button>
  </div>
  <section class="panel">
    <p class="error" v-if="error">
      {{ error }}<button @click="list">重试</button>
    </p>
    <div
      class="projectrow row wrap"
      v-for="p in show ? archived : projects"
      :key="p.id"
    >
      <span class="avatar"><FolderOpen /></span>
      <div class="truncate">
        <b>{{ p.name }}</b>
        <small v-if="p.visibility === 'agent_private'">Agent 私有</small>
        <small v-if="p.visibility === 'workspace_shared'">共享项目</small
        ><small v-if="p.is_default">默认</small>
        <p>
          {{ new Date(p.created_at).toLocaleDateString() }} 创建
          {{ current?.id === p.id ? " · 当前项目" : "" }}
        </p>
      </div>
      <div class="spacer"></div>
      <button v-if="show" :disabled="pending" @click="act('restore', p)">
        <RotateCcw />恢复
      </button>
      <template v-else
        ><button
          v-if="!p.is_default"
          :disabled="pending"
          @click="act('default', p)"
        >
          <Star />设为默认</button
        ><button
          v-if="!p.is_default"
          :disabled="pending"
          @click="act('archive', p)"
        >
          <Archive />归档</button
        ><button class="outline" @click="choose(p.id)">
          打开<ArrowUpRight /></button
      ></template>
      <Members
        v-if="!show && p.visibility === 'workspace_shared'"
        :project-id="p.id"
      />
    </div>
    <div class="empty" v-if="show && !archived.length">
      <Archive />暂无归档项目
    </div>
  </section>
  <Agents />
</template>
