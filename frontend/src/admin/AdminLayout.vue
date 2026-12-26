<script setup lang="ts">
import { ref } from "vue";
import {
  SlidersHorizontal,
  ShieldCheck,
  Boxes,
  LayoutDashboard,
  ArrowLeft,
  LogOut,
  Menu,
  Download,
} from "@lucide/vue";
import { user, page, go, logout } from "../state";
const mobile = ref(false);
</script>
<template>
  <div v-if="user?.is_admin">
    <div v-if="mobile" class="scrim" @click="mobile = false"></div>
    <aside :class="{ show: mobile }">
      <div class="brand"><ShieldCheck />系统管理后台</div>
      <nav @click="mobile = false">
        <small>平台管理</small>
        <button :class="{ active: page === 'admin' }" @click="go('admin')">
          <LayoutDashboard />平台概览
        </button>
        <button
          :class="{ active: page === 'versions' }"
          @click="go('versions')"
        >
          <Boxes />引擎管理
        </button>
        <button
          v-if="user.shared_engine"
          :class="{ active: page === 'engineSettings' }"
          @click="go('engineSettings')"
        >
          <SlidersHorizontal />共享引擎设置
        </button>
        <button :class="{ active: page === 'updates' }" @click="go('updates')">
          <Download />平台升级
        </button>
      </nav>
      <button class="status" @click="go('home')">
        <ArrowLeft />返回知识空间
      </button>
      <footer>
        <div class="truncate">{{ user.email }}<small>平台管理员</small></div>
        <button title="退出登录" @click="logout"><LogOut /></button>
      </footer>
    </aside>
    <main class="content">
      <header>
        <button class="hamburger" aria-label="菜单" @click="mobile = true">
          <Menu /></button
        ><img class="brandmark" src="/logo.svg" alt="" /><b
          >Memora　/　系统管理</b
        >
      </header>
      <div class="canvas"><RouterView /></div>
    </main>
  </div>
</template>
<style scoped>
aside {
  background: #152f3d;
  color: white;
  overflow-y: auto;
}
.brand,
button {
  color: #eef7fa;
}
small {
  color: #b4cad5;
}
button:hover,
.active {
  background: #2d505f;
  color: white;
}
footer {
  border-color: #345464;
}
.status {
  justify-content: flex-start;
}
.status svg {
  margin: 0;
}
header button {
  color: #152f3d;
}
.brandmark {
  width: 24px;
  height: 24px;
  border-radius: 7px;
  flex: none;
}
</style>
