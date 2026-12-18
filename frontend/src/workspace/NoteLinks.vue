<script setup lang="ts">
import Graph from "../Graph.vue";
import { ArrowDownLeft, ArrowUpRight, FileText } from "@lucide/vue";
import { computed } from "vue";
import { graph, go, note } from "../state";
const groups = computed(() => {
  const incoming: string[] = [],
    outgoing: string[] = [];
  for (const edge of graph.value?.edges ?? []) {
    if (edge.target === note.value) incoming.push(edge.source);
    if (edge.source === note.value) outgoing.push(edge.target);
  }
  return [
    { label: "反向链接", paths: incoming },
    { label: "出站链接", paths: outgoing },
  ];
});
</script>
<template>
  <section class="links">
    <Graph v-if="graph && note" :focus-path="note" />
    <div v-if="graph && note" class="list">
      <details v-for="(group, i) in groups" :key="group.label" open>
        <summary>
          <component :is="i ? ArrowUpRight : ArrowDownLeft" />{{ group.label
          }}<small>{{ group.paths.length }}</small>
        </summary>
        <button
          v-for="path in group.paths"
          :key="path"
          :title="path"
          @click="go('notes', path)"
        >
          <FileText /><span class="truncate">{{
            path.replace(/\.md$/i, "")
          }}</span>
        </button>
        <p v-if="!group.paths.length">
          {{ i ? "输入 [[笔记名称]] 建立链接" : "还没有笔记引用此文" }}
        </p>
      </details>
    </div>
    <p v-else>打开笔记后，在这里查看关联。</p>
  </section>
</template>
<style scoped>
.links {
  display: none;
  flex: none;
  width: clamp(250px, 21vw, 340px);
  overflow: auto;
  background: #fafafd;
  border-left: 1px solid var(--line);
}
.linked .links {
  display: block;
}
.links :deep(.map) {
  height: 250px;
  min-height: 0;
  border: 0;
  border-radius: 0;
  background: none;
  box-shadow: none;
}
.links :deep(.plot) {
  min-height: 0;
  background: radial-gradient(#e4e2eb 0.8px, transparent 1px) 0 0/16px 16px;
}
.links :deep(.head) {
  min-height: 44px;
  padding: 6px 14px;
  border: 0;
}
.links :deep(h2),
summary {
  font-size: 13px;
  font-weight: 600;
}
.links :deep(.plot text) {
  font-size: 11px;
  fill: #535061;
}
details {
  padding: 12px;
  border-top: 1px solid var(--line);
}
summary,
button {
  display: flex;
  align-items: center;
  gap: 7px;
}
summary {
  cursor: pointer;
  padding: 5px;
  margin-bottom: 8px;
}
small {
  margin-left: auto;
}
p {
  font-size: 13px;
  padding: 7px;
}
button {
  width: 100%;
  justify-content: flex-start;
  font-size: 13px;
  text-align: left;
}
.links :deep(svg:not(.plot > svg)) {
  width: 16px;
  height: 16px;
  color: #81749f;
}
@media (max-width: 1100px) {
  .links {
    position: fixed;
    inset: 0 0 0 auto;
    width: min(84vw, 320px);
    z-index: 8;
  }
}
</style>
