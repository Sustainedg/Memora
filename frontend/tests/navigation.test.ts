import { expect, it, vi, afterEach, beforeEach } from "vitest";
import { effectScope } from "vue";
import { router } from "../src/router";
import { destination } from "../src/navigation";
import {
  clear,
  current,
  availableProjects,
  projects,
  graph,
  user,
  problem,
  refresh,
  dirty,
  note,
} from "../src/state";
import * as client from "../src/api/client";
import { useResource } from "../src/api/resource";
beforeEach(() => {
  vi.stubGlobal("sessionStorage", {
    getItem: () => null,
    setItem: vi.fn(),
    removeItem: vi.fn(),
  });
  user.value = { id: "member", email: "member@example.com", is_admin: false };
});
afterEach(() => {
  clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
it("guards both admin routes and keeps the member signed in", async () => {
  vi.spyOn(client, "api").mockResolvedValue([]);
  for (const path of ["/admin", "/admin/engine"]) {
    await router.push(path);
    expect(router.currentRoute.value.name).toBe("home");
    expect(user.value?.id).toBe("member");
  }
  clear();
  await router.push("/admin");
  expect(router.currentRoute.value.name).toBe("login");
});
it("opens admin directly without fetching project content", async () => {
  user.value!.is_admin = true;
  const call = vi.spyOn(client, "api");
  await router.push("/admin");
  expect(router.currentRoute.value.name).toBe("admin");
  expect(call).not.toHaveBeenCalled();
});
it("never reads the default project for an explicit missing ID", async () => {
  const call = vi
    .spyOn(client, "api")
    .mockResolvedValue([{ id: "default", is_default: true }]);
  await refresh("foreign");
  expect(current.value).toBeUndefined();
  expect(problem.value).toContain("项目不可用");
  expect(call).toHaveBeenCalledTimes(1);
  expect(() => destination("notes", undefined, "same.md")).toThrow();
});
it("skips a missing folder on entry but never substitutes another explicit project", async () => {
  const call = vi.spyOn(client, "api").mockResolvedValue([
    { id: "gap", is_default: true, available: false },
    { id: "healthy", available: true },
  ]);
  vi.stubGlobal("sessionStorage", {
    getItem: () => "gap",
    setItem: vi.fn(),
    removeItem: vi.fn(),
  });
  await refresh();
  expect(current.value?.id).toBe("healthy");
  expect(projects.value).toHaveLength(2);
  expect(availableProjects.value.map((p) => p.id)).toEqual(["healthy"]);
  await refresh("gap");
  expect(current.value).toBeUndefined();
  expect(graph.value).toBeUndefined();
  expect(problem.value).toContain("检查同步目录");
  expect(call.mock.calls.map(([url]) => url)).toEqual([
    "workspace/projects",
    "workspace/projects",
  ]);
});
it("retains the editor when a refresh detects that the folder vanished", async () => {
  const call = vi
    .spyOn(client, "api")
    .mockResolvedValue([{ id: "draft", available: true }]);
  await refresh();
  dirty.value = true;
  call.mockResolvedValue([{ id: "draft", available: false }]);
  await refresh("draft");
  expect(current.value?.id).toBe("draft");
  expect(problem.value).toContain("草稿");
});
it("retains note scope and protects unsaved edits", async () => {
  vi.spyOn(client, "api").mockResolvedValue([]);
  await router.push(destination("notes", "first", "目录/笔记.md"));
  expect(note.value).toBe("目录/笔记.md");
  dirty.value = true;
  vi.stubGlobal("confirm", () => false);
  await router.push(destination("notes", "other", "目录/笔记.md"));
  expect(router.currentRoute.value.params.projectId).toBe("first");
  expect(dirty.value).toBe(true);
});
it("reports overview failures and ignores late responses after leaving", async () => {
  let finish!: (value: number) => void;
  vi.spyOn(client, "api")
    .mockRejectedValueOnce(Error("暂不可用"))
    .mockReturnValueOnce(new Promise<number>((r) => (finish = r)));
  const scope = effectScope();
  const resource = scope.run(() => useResource<number>("workspace/overview"))!;
  await vi.waitFor(() => expect(resource.error.value).toBe("暂不可用"));
  const request = resource.load();
  scope.stop();
  finish(123);
  await request;
  expect(resource.data.value).toBeUndefined();
});

it("loads the project list before the workspace opens a specific notes route", async () => {
  const call = vi
    .spyOn(client, "api")
    .mockResolvedValue([{ id: "active", is_default: true }]);
  await router.push("/app");
  await vi.waitFor(() => expect(current.value?.id).toBe("active"));
  expect(call.mock.calls.map(([url]) => url)).toEqual(["workspace/projects"]);
});
it("ignores an old account's pending project list after logout", async () => {
  let finish!: (value: unknown) => void;
  vi.spyOn(client, "api").mockReturnValueOnce(new Promise((r) => (finish = r)));
  const pending = refresh("old");
  clear();
  user.value = { id: "new", email: "other@example.com", is_admin: false };
  finish([{ id: "old", is_default: true }]);
  await pending;
  expect(current.value).toBeUndefined();
});

it("keeps configuration in settings and preserves old bookmarks", () => {
  for (const name of [
    "profile",
    "agents",
    "credentials",
    "settings",
    "sync",
    "projects",
    "space",
  ]) {
    const route = router.resolve({ name });
    expect(route.path.startsWith("/app/settings")).toBe(true);
    expect(route.meta.settings).toBe(true);
  }
  expect(router.resolve("/app/agents").meta.settings).toBe(true);
  expect(
    router.resolve("/app/projects/sample/notes").meta.settings,
  ).toBeUndefined();
});
it("retains only the admin destination when arriving signed out", async () => {
  clear();
  await router.push("/admin/engine");
  expect(router.currentRoute.value.query.area).toBe("platform");
});

it("redirects the hidden engine page to the platform overview", async () => {
  user.value!.is_admin = true;
  vi.spyOn(client, "api").mockResolvedValue(null);
  await router.push("/admin/engine");
  expect(router.currentRoute.value.name).toBe("admin");
  expect(router.currentRoute.value.path).toBe("/admin");
});

it("共享引擎下个人维护入口失效，配置仅在后台开放", async () => {
  user.value!.shared_engine = true;
  vi.spyOn(client, "api").mockResolvedValue([]);
  for (const path of ["/app/settings/preferences", "/app/sync"]) {
    await router.push(path);
    expect(router.currentRoute.value.name).toBe("profile");
  }
  await router.push("/admin/engine/settings");
  expect(router.currentRoute.value.name).toBe("home");
  user.value!.is_admin = true;
  await router.push("/admin/engine/settings");
  expect(router.currentRoute.value.name).toBe("engineSettings");
});

it("falls back to the platform overview when the shared engine is disabled", async () => {
  user.value!.is_admin = true;
  user.value!.shared_engine = false;
  await router.push("/admin/engine");
  await router.push("/admin/engine/settings");
  expect(router.currentRoute.value.name).toBe("admin");
  expect(router.currentRoute.value.path).toBe("/admin");
});
