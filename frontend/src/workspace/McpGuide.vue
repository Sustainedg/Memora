<script setup lang="ts">
import { mcpConfig } from "../agents";
const config = mcpConfig(window.location.origin);
</script>
<template>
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
        在各自的客户端调用 <code>list_projects</code>，确认返回的私有项目 ID
        与下方所属项目一致。
      </li>
    </ol>
    <template v-if="config">
      <b>Codex 配置 · config.toml</b>
      <pre>{{ config }}</pre>
      <p>
        在各自的启动环境中设置
        MEMORA_AGENT_TOKEN，只填凭证本身。远程连接请使用平台 HTTPS
        地址，并由管理员设置 MEMORA_MCP_ORIGIN。
      </p>
    </template>
    <p v-else>
      请使用 HTTPS 平台地址并配置 MEMORA_MCP_ORIGIN，再连接
      /mcp/agent。仅本机回环地址可以使用 HTTP。
    </p>
  </details>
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
</style>
