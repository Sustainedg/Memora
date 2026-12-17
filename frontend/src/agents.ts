import { onScopeDispose, ref, watch } from "vue";
import { api, send } from "./api/client";
import type { Agent } from "./api/contracts";
import { user, refresh } from "./state";

const base = "workspace/agents";

export function useAgents() {
  const items = ref<Agent[]>([]),
    busy = ref(false),
    error = ref(""),
    secret = ref(""),
    message = ref(""),
    name = ref("");
  let generation = 0,
    requestId = "",
    previous = "";
  function reset() {
    generation++;
    items.value = [];
    secret.value =
      error.value =
      name.value =
      message.value =
      requestId =
      previous =
        "";
    busy.value = false;
  }
  watch(user, reset, { flush: "sync" });
  onScopeDispose(reset);

  async function run(path?: string, body?: unknown, method = "POST") {
    if (busy.value || !user.value) return;
    const current = generation;
    busy.value = true;
    error.value = message.value = "";
    try {
      if (path !== undefined) {
        secret.value = "";
        const result = await send<{ token?: string }>(
          base + path,
          method,
          body,
        );
        if (current !== generation) return;
        secret.value = result.token || "";
        message.value = "已更新 Agent";
        if (path === "") {
          name.value = previous = requestId = "";
          await refresh();
          if (current !== generation) return;
        }
      }
      const list = await api<Agent[]>(base);
      if (current === generation) items.value = list;
    } catch (e) {
      if (current === generation) error.value = (e as Error).message;
    } finally {
      if (current === generation) busy.value = false;
    }
  }
  function create() {
    if (!name.value || busy.value) return;
    if (previous !== name.value) {
      // UUID also works on self-hosted LAN origins without randomUUID().
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      bytes[6] = (bytes[6] & 15) | 64;
      bytes[8] = (bytes[8] & 63) | 128;
      requestId = Array.from(bytes, (b) =>
        b.toString(16).padStart(2, "0"),
      ).join("");
      previous = name.value;
    }
    return run("", { name: name.value, request_id: requestId });
  }
  return { items, busy, error, secret, message, name, run, create };
}

export function mcpConfig(origin: string) {
  const url = new URL("/mcp/agent", origin);
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (!local && url.protocol !== "https:") return "";
  return [
    "[mcp_servers.memora]",
    'url = "' + url.href + '"',
    'bearer_token_env_var = "MEMORA_AGENT_TOKEN"',
  ].join("\n");
}
