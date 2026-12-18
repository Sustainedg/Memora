import { expect, it, vi } from "vitest";
import { api, ApiError } from "../src/api/client";
import { createSearch, searchPreview } from "../src/search";
vi.mock("../src/api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/client")>()),
  api: vi.fn(),
}));
it("sends the selected projects once and drops late responses on account change", async () => {
  const state = createSearch();
  vi.mocked(api).mockResolvedValueOnce([{ project_id: "a", path: "memo.md" }]);
  const job = state.run(" 宠物 ", ["a", "b"], "vector");
  await state.run("宠物", ["a"], "vector");
  expect(api).toHaveBeenCalledTimes(1);
  expect(api).toHaveBeenCalledWith(
    "workspace/projects/search",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({
        q: "宠物",
        project_ids: ["a", "b"],
        mode: "vector",
      }),
    }),
  );
  state.reset();
  await job;
  expect(state.hits.value).toBeUndefined();
});
it("clears old hits on errors and permits retries", async () => {
  const state = createSearch();
  vi.mocked(api)
    .mockResolvedValueOnce([])
    .mockRejectedValueOnce(new ApiError(409, "请同步项目"))
    .mockResolvedValueOnce([]);
  await state.run("猫", ["a"], "indexed");
  await state.run("猫", ["a"], "hybrid");
  expect(state.error.value).toBe("请同步项目");
  expect(state.hits.value).toBeUndefined();
  await state.run("猫", ["a"], "hybrid");
  expect(state.error.value).toBe("");
  expect(state.hits.value).toEqual([]);
});
it("omits generated metadata without changing ordinary previews", () => {
  expect(
    searchPreview("---\r\npermalink: hidden\r\n---\r\n# 记录\r\n番茄种植"),
  ).toBe("记录\n番茄种植");
  expect(searchPreview("---\ntitle: incomplete")).toBe("打开笔记查看正文");
  expect(searchPreview("正文\n---\n备注")).toBe("正文\n---\n备注");
});
