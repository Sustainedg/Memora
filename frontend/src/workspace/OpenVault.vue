<script setup lang="ts">
import { watch } from "vue";
import { current, problem } from "../state";
import { router, destination } from "../navigation";
watch(
  current,
  (p) => {
    if (p) void router.replace(destination("notes", p.id));
  },
  { immediate: true },
);
</script>
<template><p v-if="!problem">正在打开笔记…</p></template>
