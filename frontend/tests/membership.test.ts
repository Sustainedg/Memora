import { expect, it, vi } from "vitest";
import { membership } from "../src/membership";
import { api, send } from "../src/api/client";
vi.mock("../src/api/client", () => ({
  api: vi.fn(),
  send: vi.fn(),
  projectsUrl: "workspace/projects",
}));
it("sends one versioned grant and discards responses after leaving the account", async () => {
  const state = membership("p");
  vi.mocked(api).mockResolvedValue({ version: 4, members: [] });
  await state.refresh();
  const first = state.refresh({ id: "a", access: "read" });
  await state.refresh({ id: "a", access: "delete" });
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith("workspace/projects/p/members/a", "PUT", {
    version: 4,
    access: "read",
  });
  state.dispose();
  await first;
  expect(state.data.value).toBeUndefined();
});
it("clears stale controls on conflicts and reloads the latest version", async () => {
  const state = membership("p");
  vi.mocked(api)
    .mockResolvedValueOnce({ version: 1, members: [] })
    .mockResolvedValueOnce({ version: 2, members: [] });
  await state.refresh();
  vi.mocked(send).mockRejectedValueOnce(new Error("conflict"));
  await state.refresh({ id: "a", access: "none" });
  expect(state.data.value).toBeUndefined();
  expect(state.error.value).toBe("conflict");
  await state.refresh();
  expect(state.data.value?.version).toBe(2);
});
