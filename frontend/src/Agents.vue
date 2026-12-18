<script setup lang="ts">
import { onMounted } from "vue";
import { Bot, KeyRound, Plus } from "@lucide/vue";
import { useAgents } from "./agents";
import McpGuide from "./workspace/McpGuide.vue";
import { projects, go } from "./state";
const { items, busy, error, secret, message, name, run, create } = useAgents();
defineProps<{ credentialsOnly?: boolean }>();
onMounted(() => run());
function change(path: string, prompt: string, method = "POST") {
  if (confirm(prompt)) void run(path, undefined, method);
}
</script>
<template>
  <section class="block">
    <h1>{{ credentialsOnly ? "访问凭据" : "我的 Agent" }}</h1>
    <button
      class="link"
      @click="go(credentialsOnly ? 'agents' : 'credentials')"
    >
      {{ credentialsOnly ? "管理 Agent" : "签发和管理凭据" }} →
    </button>
    <p>
      创建时会分配独立项目。签发凭证后，Agent
      可访问自己的项目和明确授权的共享项目。
    </p>
    <McpGuide v-if="credentialsOnly" />
    <form
      v-if="!credentialsOnly"
      class="panel row create wrap"
      @submit.prevent="create"
    >
      <input
        v-model.trim="name"
        required
        maxlength="64"
        placeholder="Agent 名称"
        aria-label="Agent 名称"
        :disabled="busy"
      />
      <button class="primary" :disabled="busy || !name">
        <Plus />创建 Agent
      </button>
    </form>
    <p v-if="error" role="alert" class="error">
      {{ error }} <button :disabled="busy" @click="run()">重新加载</button>
    </p>
    <p role="status">{{ busy ? "正在更新…" : message }}</p>
    <div v-if="secret" class="panel projectrow">
      <b>凭证仅显示一次，请立即保存</b>
      <p>
        在 MCP 客户端的 Bearer 认证设置中使用。请勿发送到聊天或写入项目文件。
      </p>
      <input
        class="secret"
        aria-label="新凭证"
        readonly
        :value="secret"
        @focus="($event.target as HTMLInputElement).select()"
      />
      <button @click="secret = ''">已保存，隐藏凭证</button>
    </div>
    <p v-if="!busy && !error && !items.length">
      暂无 Agent，请先在「我的 Agent」创建。
    </p>
    <div v-if="items.length" class="panel">
      <div v-for="agent in items" :key="agent.id" class="projectrow">
        <div class="row wrap">
          <Bot /><b>{{ agent.name }}</b>
          <small>{{ agent.status === "active" ? "已启用" : "已禁用" }}</small>
          <div class="spacer"></div>
          <template v-if="agent.status === 'active'">
            <button
              v-if="credentialsOnly"
              :disabled="busy"
              @click="run('/' + agent.id + '/credentials')"
            >
              <KeyRound />签发凭证
            </button>
            <button
              v-else
              :disabled="busy"
              @click="
                change(
                  '/' + agent.id + '/disable',
                  '禁用后立即撤销全部凭证，项目和文件将保留。确定禁用？',
                )
              "
            >
              禁用
            </button>
          </template>
          <button
            v-else-if="
              !credentialsOnly &&
              projects.some((p) => p.id === agent.project_id)
            "
            :disabled="busy"
            @click="run('/' + agent.id + '/enable')"
          >
            重新启用
          </button>
          <small v-else-if="!credentialsOnly">请先恢复私有项目</small>
        </div>
        <p class="identifier">项目 ID · {{ agent.project_id }}</p>
        <p v-if="credentialsOnly && !agent.credentials.length">暂无凭据</p>
        <div
          class="row wrap"
          v-for="key in credentialsOnly ? agent.credentials : []"
          :key="key.id"
        >
          <code>{{ key.key_prefix }}…</code>
          <small>{{
            key.expires_at
              ? new Date(key.expires_at).toLocaleString() + " 到期"
              : "长期有效"
          }}</small>
          <small
            >最近使用 ·
            {{
              key.last_used_at
                ? new Date(key.last_used_at).toLocaleString()
                : "暂无记录"
            }}</small
          >
          <div class="spacer"></div>
          <button
            :disabled="busy"
            @click="
              change(
                '/' + agent.id + '/credentials/' + key.id + '/rotate',
                '轮换后旧凭证立即失效。确定轮换？',
              )
            "
          >
            轮换
          </button>
          <button
            :disabled="busy"
            @click="
              change(
                '/' + agent.id + '/credentials/' + key.id,
                '撤销后该凭证立即失效。确定撤销？',
                'DELETE',
              )
            "
          >
            撤销
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
<style scoped>
.secret {
  width: 100%;
  margin: 10px 0;
  font-family: monospace;
}
.identifier,
code {
  overflow-wrap: anywhere;
}
</style>
