import { effectScope } from "vue";
import { afterEach, expect, it, vi } from "vitest";
import * as client from "../src/api/client";
import { useAgents, mcpConfig } from "../src/agents";
import { user } from "../src/state";

afterEach(() => {
  user.value = undefined;
  vi.restoreAllMocks();
});
function setup() {
  user.value = { id: "first", email: "first@example.com", is_admin: false };
  const scope = effectScope();
  return { scope, agents: scope.run(() => useAgents())! };
}
it("账号切换和卸载后丢弃凭证响应", async () => {
  for (const switchUser of [true, false]) {
    const { scope, agents } = setup();
    vi.spyOn(client, "send").mockResolvedValue({ token: "secret" });
    const pending = agents.run("/id/credentials");
    if (switchUser)
      user.value = { id: "next", email: "next@example.com", is_admin: false };
    else scope.stop();
    await pending;
    expect(agents.secret.value).toBe("");
    expect(agents.items.value).toEqual([]);
    scope.stop();
  }
});
it("阻止重复签发并允许失败后刷新", async () => {
  const { scope, agents } = setup();
  const send = vi.spyOn(client, "send").mockRejectedValue(new Error("已禁用"));
  await Promise.all([
    agents.run("/id/credentials"),
    agents.run("/id/credentials"),
  ]);
  expect(send).toHaveBeenCalledTimes(1);
  expect(agents.error.value).toBe("已禁用");
  vi.spyOn(client, "api").mockResolvedValue([]);
  await agents.run();
  expect(agents.error.value).toBe("");
  scope.stop();
});

it("MCP 模板只包含地址和环境变量引用", () => {
  expect(mcpConfig("https://memory.example.com")).toBe(
    '[mcp_servers.memora]\nurl = "https://memory.example.com/mcp/agent"\nbearer_token_env_var = "MEMORA_AGENT_TOKEN"',
  );
  expect(mcpConfig("http://127.0.0.1:8787")).toContain(
    "http://127.0.0.1:8787/mcp/agent",
  );
  expect(mcpConfig("http://memory.example.com")).toBe("");
});
