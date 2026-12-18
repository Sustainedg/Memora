<script setup lang="ts">
import { onBeforeUnmount } from "vue";
import { membership, type Access } from "./membership";
const props = defineProps<{ projectId: string }>();
const { data, busy, error, message, refresh, dispose } = membership(
  props.projectId,
);
onBeforeUnmount(dispose);
function change(id: string, event: Event) {
  const access = (event.target as HTMLSelectElement).value as Access;
  void refresh({ id, access });
}
</script>
<template>
  <details
    class="members"
    @toggle="($event.target as HTMLDetailsElement).open && refresh()"
  >
    <summary>管理成员</summary>
    <p>仅授权的 Agent 可访问。禁用期间暂停访问，归档项目会撤销全部授权。</p>
    <div class="row wrap" v-for="member in data?.members" :key="member.id">
      <label
        >{{ member.name }} {{ member.status === "active" ? "" : "（已禁用）" }}
        <select
          :value="member.access"
          :disabled="busy"
          @change="change(member.id, $event)"
        >
          <option value="none">无权限</option>
          <option value="read" :disabled="member.status !== 'active'">
            只读
          </option>
          <option value="write" :disabled="member.status !== 'active'">
            读写
          </option>
          <option value="delete" :disabled="member.status !== 'active'">
            读写和删除
          </option>
        </select></label
      >
    </div>
    <p v-if="data && !data.members.length">请先在下方创建 Agent。</p>
    <p role="status">{{ busy ? "正在更新…" : message }}</p>
    <p v-if="error" class="error">{{ error }}</p>
    <button :disabled="busy" @click="refresh()">刷新成员</button>
  </details>
</template>
<style scoped>
.members {
  flex-basis: 100%;
}
summary {
  cursor: pointer;
}
label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  width: 100%;
  margin: 4px 0;
  overflow-wrap: anywhere;
}
select {
  width: auto;
}
</style>
