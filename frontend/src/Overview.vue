<script setup lang="ts">
import {
  FileText,
  ArrowUpRight,
  ArrowRight,
  Network,
  Database,
  HardDrive,
  Clock3,
  FolderOpen,
  PenLine,
  RefreshCw,
} from "@lucide/vue";
import { current, summary, graph, go } from "./state";
import { size } from "./api/client";
import Landscape from "./Landscape.vue";
import Graph from "./Graph.vue";
</script>
<template>
  <div class="hero">
    <Landscape />
    <div>
      <small
        ><FolderOpen />当前项目
        <span v-if="current?.is_default">默认</span></small
      >
      <h1 class="truncate">{{ current?.name }}</h1>
      <button @click="go('projects')">管理项目 <ArrowUpRight /></button>
    </div>
  </div>
  <div class="stats">
    <div
      v-for="s in [
        { icon: FileText, label: '笔记总数', value: graph?.nodes.length },
        { icon: Network, label: '知识关联', value: graph?.edges.length },
        {
          icon: Database,
          label: '向量就绪',
          value: !summary
            ? undefined
            : summary.sync_pending
              ? '待同步'
              : summary?.vectors.ready + ' / ' + summary?.vectors.total,
        },
        {
          icon: HardDrive,
          label: '存储占用',
          value: summary ? size(summary.storage_bytes) : undefined,
        },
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
    <section class="panel recent">
      <div class="head">
        <h2><Clock3 />最近更新</h2>
        <button class="link" @click="go('notes')">
          全部笔记<ArrowRight />
        </button>
      </div>
      <button
        v-for="p in summary?.previews"
        :key="p.path"
        class="file"
        @click="go('notes', p.path)"
      >
        <FileText />
        <div class="truncate">
          {{ p.path.replace(/\.md$/i, "") }}
          <p class="truncate">
            {{ p.preview.replace(/[#*\n]/g, " ").trim() || "空白笔记" }}
          </p>
        </div>
        <small>{{
          new Date(p.modified).toLocaleDateString("zh-CN", {
            month: "short",
            day: "numeric",
          })
        }}</small>
      </button>
      <div class="empty" v-if="!summary?.previews.length">
        <PenLine />
        <h3>{{ summary ? "写下第一篇笔记" : "正在加载项目" }}</h3>
        <p>支持 Markdown 和 [[双向链接]]</p>
        <button class="outline" @click="go('notes', '')">开始记录</button>
      </div>
    </section>
    <Graph />
  </div>
  <button class="syncinfo" v-if="summary?.sync_pending" @click="go('versions')">
    <RefreshCw />{{
      summary.runtime.running
        ? "项目映射待同步"
        : "本地笔记可正常使用，启动引擎后可同步索引"
    }}<ArrowRight />
  </button>
</template>
