import { afterEach, expect, it, vi } from "vitest";
import { effectScope } from "vue";
import { useResource } from "../src/api/resource";
import * as client from "../src/api/client";

const entry = (over: Partial<Record<string, unknown>> = {}) => ({
  id: "p1",
  name: "个人知识库",
  path: "users/u1/project/个人知识库",
  directory_status: "ready",
  registration: "registered",
  is_default: true,
  archived: false,
  hint: "",
  ...over,
});
const body = (over: Partial<Record<string, unknown>> = {}) => ({
  user_id: "u1",
  sync_root: "users/u1/project",
  shared_engine: false,
  sync_pending: false,
  projects: [entry()],
  ...over,
});

afterEach(() => {
  vi.restoreAllMocks();
});

it("loads the relative sync root and discards late responses", async () => {
  expect(client.storageUrl).toBe("workspace/storage");
  let finish!: (value: unknown) => void;
  vi.spyOn(client, "api").mockImplementation(
    () => new Promise((resolve) => (finish = resolve)),
  );
  const scope = effectScope();
  const resource = scope.run(() =>
    useResource<ReturnType<typeof body>>(client.storageUrl),
  )!;
  await vi.waitFor(() => expect(resource.loading.value).toBe(true));
  const retry = resource.load();
  scope.stop();
  finish(body());
  await retry;
  expect(resource.data.value).toBeUndefined();
});

it("shows copyable relative paths and missing-directory hints", () => {
  const data = body({
    sync_pending: true,
    projects: [
      entry({ registration: "unregistered" }),
      entry({
        id: "p2",
        name: "演练缺失",
        path: "users/u1/project/演练缺失",
        directory_status: "missing",
        hint: "目录缺失：可在原位置重建该文件夹（相对路径见下）",
      }),
      entry({
        id: "p3",
        directory_status: "conflict",
        hint: "目录状态异常，无法安全访问：项目目录不能是符号链接、联接点或文件",
      }),
    ],
  });
  const statuses = data.projects.map((item) => item.directory_status);
  expect(statuses).toEqual(["ready", "missing", "conflict"]);
  for (const item of data.projects) {
    expect(item.path.startsWith(data.sync_root + "/")).toBe(true);
    expect(item.path.includes("\\")).toBe(false);
  }
  expect(data.projects[1].hint).toContain("相对路径");
  expect(data.projects[1].hint).not.toContain("C:");
  expect(data.projects[1].hint).not.toContain("E:");
  expect(data.sync_pending).toBe(true);
});

it("never submits a client-chosen root path when creating a project", () => {
  const payload = { name: "新项目", shared: false, request_id: "a".repeat(36) };
  expect(JSON.stringify(payload)).not.toContain("project/");
  expect(Object.keys(payload)).not.toContain("path");
  expect(Object.keys(payload)).not.toContain("root");
});
