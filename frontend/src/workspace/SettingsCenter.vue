<script setup lang="ts">
import {
  UserRound,
  FolderKanban,
  Bot,
  KeyRound,
  RefreshCw,
  SlidersHorizontal,
  ChartNoAxesColumn,
  LogOut,
} from "@lucide/vue";
import { go, page, logout, user } from "../state";
const items = [
  ["profile", "个人资料", UserRound],
  ["space", "空间统计", ChartNoAxesColumn],
  ["projects", "项目管理", FolderKanban],
  ["agents", "我的 Agent", Bot],
  ["credentials", "访问凭据", KeyRound],
  ["settings", "工作区设置", SlidersHorizontal],
  ["sync", "知识库与索引", RefreshCw],
] as const;
</script>
<template>
  <div class="preferences">
    <div class="categories">
      <h2>设置中心</h2>
      <button
        v-for="[id, title, icon] in items.filter(
          ([id]) =>
            !user?.shared_engine || (id !== 'settings' && id !== 'sync'),
        )"
        :key="id"
        :class="{ selected: id === page }"
        @click="go(id)"
      >
        <component :is="icon" />{{ title }}
      </button>
      <button class="exit" @click="logout"><LogOut />退出登录</button>
    </div>
    <div class="body" :key="String(page)"><RouterView /></div>
  </div>
</template>
<style scoped>
.preferences {
  display: grid;
  grid-template-columns: 214px minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}
.categories {
  background: #f7f7f9;
  padding: 24px 13px;
  border-right: 1px solid var(--line);
  overflow: auto;
}
h2 {
  padding: 0 12px 20px;
}
.categories button {
  width: 100%;
  justify-content: flex-start;
  margin-bottom: 4px;
}
.exit {
  margin-top: 24px;
}
.body {
  overflow: auto;
  padding: clamp(18px, 4vw, 56px);
  min-width: 0;
}
.body :deep(h1) {
  font-size: 23px;
}
.body :deep(.block:first-child) {
  padding: 0;
  margin: 0;
}
@media (max-width: 850px) {
  .preferences {
    display: flex;
    flex-direction: column;
  }
  .categories {
    display: flex;
    flex: none;
    gap: 6px;
    padding: 9px;
    border-bottom: 1px solid var(--line);
  }
  .categories button {
    width: auto;
    flex: none;
    margin: 0;
  }
  .categories h2 {
    display: none;
  }
  .body {
    flex: 1;
  }
}
</style>
