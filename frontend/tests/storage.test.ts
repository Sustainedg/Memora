// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vitest";
import { effectScope } from "vue";
import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import { useResource } from "../src/api/resource";
import type {
  Project,
  WorkspaceStorage,
  WorkspaceStorageEntry,
} from "../src/api/contracts";
import * as state from "../src/state";
import Projects from "../src/Projects.vue";

const mocks = vi.hoisted(() => ({
  api: vi.fn<(url: string, options?: unknown) => Promise<unknown>>(),
  send: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
}));

vi.mock("../src/api/client", () => ({
  api: mocks.api,
  send: mocks.send,
  projectsUrl: "workspace/projects",
  storageUrl: "workspace/storage",
}));

vi.mock("../src/state", async () => {
  const { ref } = await import("vue");
  return {
    projects: ref([]),
    current: ref(undefined),
    choose: vi.fn(),
    refresh: vi.fn(),
    toast: vi.fn(),
  };
});

const MISSING_HINT =
  "目录缺失：请暂停同步，检查挂载并恢复原目录及其中的原始文件" +
  "（相对路径见下）；不要新建同名空文件夹，也不要删除登记来重建项目";

const entry = (
  over: Partial<WorkspaceStorageEntry> = {},
): WorkspaceStorageEntry => ({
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

const body = (over: Partial<WorkspaceStorage> = {}): WorkspaceStorage => ({
  user_id: "u1",
  sync_root: "users/u1/project",
  shared_engine: false,
  sync_pending: false,
  projects: [entry()],
  ...over,
});

const project = (over: Partial<Project> = {}): Project => ({
  id: "p1",
  name: "个人知识库",
  is_default: true,
  created_at: "2026-01-01T00:00:00Z",
  state: "active",
  visibility: "user_private",
  ...over,
});

function routeApi(
  storage: WorkspaceStorage | Promise<WorkspaceStorage>,
  archived: Project[] = [],
) {
  mocks.api.mockImplementation((url: string) => {
    if (url === "workspace/storage") return Promise.resolve(storage);
    if (url === "workspace/projects/archived") return Promise.resolve(archived);
    return Promise.reject(new Error("unexpected request: " + url));
  });
}

function mountProjects() {
  return mount(Projects, { global: { stubs: { Members: true } } });
}

enableAutoUnmount(afterEach);

afterEach(() => {
  vi.clearAllMocks();
  state.projects.value = [];
  state.current.value = undefined;
});

it("loads the relative sync root and discards late responses", async () => {
  expect(mocks.api).toBeDefined();
  let finish!: (value: unknown) => void;
  mocks.api.mockImplementation(
    () => new Promise((resolve) => (finish = resolve)),
  );
  const scope = effectScope();
  const resource = scope.run(() =>
    useResource<WorkspaceStorage>("workspace/storage"),
  )!;
  await vi.waitFor(() => expect(resource.loading.value).toBe(true));
  scope.stop();
  finish(body());
  await Promise.resolve();
  expect(resource.data.value).toBeUndefined();
});

it("renders archived projects without a pending-sync warning and shows missing-directory recovery", async () => {
  routeApi(
    body({
      sync_pending: true,
      projects: [
        entry(),
        entry({
          id: "p2",
          name: "旧项目",
          archived: true,
          registration: "archived",
          is_default: false,
        }),
        entry({
          id: "p3",
          name: "演练缺失",
          path: "users/u1/project/演练缺失",
          directory_status: "missing",
          registration: "unregistered",
          is_default: false,
          hint: MISSING_HINT,
        }),
      ],
    }),
    [project({ id: "p2", name: "旧项目", is_default: false })],
  );
  state.projects.value = [project()];
  const wrapper = mountProjects();
  await flushPromises();

  const archived = wrapper
    .findAll(".projectrow")
    .find((row) => row.text().includes("旧项目"));
  expect(archived).toBeDefined();
  expect(archived!.text()).toContain("已归档");
  expect(archived!.text()).not.toContain("待同步");

  const missing = wrapper
    .findAll(".projectrow")
    .find((row) => row.text().includes("演练缺失"));
  expect(missing).toBeDefined();
  expect(missing!.text()).toContain("目录缺失");
  expect(missing!.text()).toContain("暂停同步");
  expect(missing!.text()).toContain("恢复原目录");
  expect(missing!.text()).not.toContain("可在原位置重建");
});

it("creates a project through the component without any client-chosen path", async () => {
  routeApi(body(), []);
  mocks.send.mockResolvedValue(
    project({ id: "new-id", name: "新项目", is_default: false }),
  );
  state.projects.value = [];
  const wrapper = mountProjects();
  await wrapper.find('input[placeholder="输入新项目名称"]').setValue("新项目");
  await wrapper.find("form.create").trigger("submit");
  await flushPromises();

  expect(mocks.send).toHaveBeenCalledTimes(1);
  const [url, method, payload] = mocks.send.mock.calls[0];
  expect(url).toBe("workspace/projects");
  expect(method).toBe("POST");
  const sent = payload as Record<string, unknown>;
  expect(sent).toMatchObject({ name: "新项目", shared: false });
  expect(typeof sent.request_id).toBe("string");
  expect(Object.keys(sent)).not.toContain("path");
  expect(Object.keys(sent)).not.toContain("root");
  expect(state.choose).toHaveBeenCalledWith("new-id");
});

it("shows the storage error in the component and retries on demand", async () => {
  let storageCalls = 0;
  mocks.api.mockImplementation((url: string) => {
    if (url === "workspace/projects/archived") return Promise.resolve([]);
    if (url === "workspace/storage") {
      storageCalls += 1;
      if (storageCalls === 1)
        return Promise.reject(new Error("存储接口不可用"));
      return Promise.resolve(body());
    }
    return Promise.reject(new Error("unexpected request: " + url));
  });
  const wrapper = mountProjects();
  await flushPromises();

  const alert = wrapper.find('[role="alert"]');
  expect(alert.exists()).toBe(true);
  expect(alert.text()).toContain("存储接口不可用");
  const retry = alert
    .findAll("button")
    .find((button) => button.text() === "重试");
  expect(retry).toBeDefined();
  await retry!.trigger("click");
  await flushPromises();
  expect(wrapper.find('[role="alert"]').exists()).toBe(false);
  expect(wrapper.text()).toContain("users/u1/project/");
});

it("copies relative paths from the component and reports clipboard failures", async () => {
  const writeText = vi
    .fn<(value: string) => Promise<void>>()
    .mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  routeApi(
    body({
      projects: [entry({ path: "users/u1/project/项目甲" })],
    }),
    [],
  );
  state.projects.value = [project()];
  const wrapper = mountProjects();
  await flushPromises();

  const syncButton = wrapper
    .findAll("button")
    .find((button) => button.text().includes("复制相对路径"))!;
  const projectRow = wrapper
    .findAll(".projectrow")
    .find((row) => row.text().includes("项目甲"))!;
  const projectButton = projectRow
    .findAll("button")
    .find((button) => button.text().includes("复制相对路径"))!;
  await syncButton.trigger("click");
  await flushPromises();
  expect(writeText).toHaveBeenNthCalledWith(1, "users/u1/project/");
  expect(syncButton.text()).toContain("已复制");
  await projectButton.trigger("click");
  await flushPromises();
  expect(writeText).toHaveBeenNthCalledWith(2, "users/u1/project/项目甲");

  writeText.mockRejectedValueOnce(new Error("denied"));
  await projectButton.trigger("click");
  await flushPromises();
  expect(state.toast).toHaveBeenCalledWith("复制失败，请手动选择文本复制");
});

it("aborts the previous account's storage request and ignores its late response", async () => {
  let finishFirst!: (value: WorkspaceStorage) => void;
  const first = new Promise<WorkspaceStorage>(
    (resolve) => (finishFirst = resolve),
  );
  const signals: AbortSignal[] = [];
  mocks.api.mockImplementation((url: string, options?: unknown) => {
    if (url === "workspace/projects/archived") return Promise.resolve([]);
    if (url !== "workspace/storage") {
      return Promise.reject(new Error("unexpected request: " + url));
    }
    const signal = (options as { signal?: AbortSignal } | undefined)?.signal;
    if (signal) signals.push(signal);
    if (signals.length === 1) return first;
    return Promise.resolve(
      body({
        user_id: "u2",
        sync_root: "users/u2/project",
        projects: [entry({ path: "users/u2/project/乙" })],
      }),
    );
  });
  state.projects.value = [project()];
  const previous = mountProjects();
  await vi.waitFor(() => expect(signals.length).toBe(1));
  previous.unmount();
  expect(signals[0].aborted).toBe(true);

  const current = mountProjects();
  await flushPromises();
  expect(current.text()).toContain("users/u2/project/");
  expect(current.text()).not.toContain("users/u1/project");

  finishFirst(body());
  await flushPromises();
  expect(current.text()).toContain("users/u2/project/");
  expect(current.text()).not.toContain("users/u1/project");
});
