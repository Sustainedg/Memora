<script setup lang="ts">
import { onMounted, onBeforeUnmount } from "vue";
import { dirty, notice, user, sessionError, clear } from "./state";
import { router } from "./navigation";
import { monitorInstallation } from "./installation";
import { monitorUpdates } from "./updates";

monitorInstallation();
monitorUpdates();
function expire() {
  clear();
  sessionError.value = "登录已过期，请重新登录";
  void router.replace("/login");
}
function unload(e: BeforeUnloadEvent) {
  if (dirty.value) {
    e.preventDefault();
    e.returnValue = true;
  }
}
onMounted(() => {
  window.addEventListener("session-expired", expire);
  window.addEventListener("beforeunload", unload);
});
onBeforeUnmount(() => {
  window.removeEventListener("session-expired", expire);
  window.removeEventListener("beforeunload", unload);
});
</script>
<template>
  <RouterView v-if="user || $route.name === 'login'" :key="user?.id" />
  <div v-else class="center">正在打开工作区…</div>
  <div class="toast" role="status" v-if="notice">{{ notice }}</div>
</template>
