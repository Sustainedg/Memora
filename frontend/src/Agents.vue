<script setup lang="ts">
import { onMounted } from "vue";
import { Bot, KeyRound, Plus } from "@lucide/vue";
import { useAgents, mcpConfig } from "./agents";
import { projects } from "./state";
const { items, busy, error, secret, message, name, run, create } = useAgents();
const config = mcpConfig(window.location.origin);
onMounted(() => run());
function change(path: string, prompt: string, method = "POST") {
  if (confirm(prompt)) void run(path, undefined, method);
}
</script>
<template>
  <section class="block">
    <h2>Agent 私有记忆</h2>
    <p>
      创建时会分配独立项目。签发凭证后，Agent
      可访问自己的项目和明确授权的共享项目。
    </p>
    <details class="panel setup">
      <summary>如何通过 MCP 连接独立知识库</summary>
      <ol>
        <li>
          为每个智能体分别创建 Agent，点击对应的「签发凭证」。同一 Agent
          的多个凭证访问同一个项目。
        </li>
        <li>
          选择 Streamable HTTP，将各自的凭证放入客户端的 Bearer
          认证设置。每个智能体只加载自己的凭证。
        </li>
        <li>
          在各自的客户端调用 <code>list_projects</code>，核对唯一返回的 ID
          与下方所属项目一致。
        </li>
      </ol>
      <template v-if="config">
        <b>Codex 配置 · config.toml</b>
        <pre>{{ config }}</pre>
        <p>
          在各自的启动环境中设置
          MEMORA_AGENT_TOKEN，只填凭证本身。远程连接请使用平台 HTTPS
          地址，并由管理员设置 BMP_MCP_ORIGIN。
        </p>
      </template>
      <p v-else>
        请使用 HTTPS 平台地址并配置 BMP_MCP_ORIGIN，再连接
        /mcp/agent。仅本机回环地址可以使用 HTTP。
      </p>
    </details>
    <form class="panel row create wrap" @submit.prevent="create">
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
    <div v-if="items.length" class="panel">
      <div v-for="agent in items" :key="agent.id" class="projectrow">
        <div class="row wrap">
          <Bot /><b>{{ agent.name }}</b>
          <small>{{ agent.status === "active" ? "已启用" : "已禁用" }}</small>
          <div class="spacer"></div>
          <template v-if="agent.status === 'active'">
            <button
              :disabled="busy"
              @click="run('/' + agent.id + '/credentials')"
            >
              <KeyRound />签发凭证
            </button>
            <button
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
            v-else-if="projects.some((p) => p.id === agent.project_id)"
            :disabled="busy"
            @click="run('/' + agent.id + '/enable')"
          >
            重新启用
          </button>
          <small v-else>请先恢复私有项目</small>
        </div>
        <p class="identifier">项目 ID · {{ agent.project_id }}</p>
        <div class="row wrap" v-for="key in agent.credentials" :key="key.id">
          <code>{{ key.key_prefix }}…</code>
          <small>{{
            key.expires_at
              ? new Date(key.expires_at).toLocaleString() + " 到期"
              : "长期有效"
          }}</small>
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
.setup {
  margin-top: 14px;
  padding: 14px 20px;
}
summary {
  color: var(--green);
  cursor: pointer;
  font-weight: 600;
}
ol {
  padding-left: 20px;
  line-height: 1.9;
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: var(--tint);
  padding: 12px;
  border-radius: 8px;
}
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
