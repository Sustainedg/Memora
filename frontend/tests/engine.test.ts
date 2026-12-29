// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { effectScope } from "vue";
import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import type {
  EngineCompatibility,
  EngineCompatibilityRecord,
  EngineJob,
  EngineStatus,
  InstallationCatalog,
} from "../src/api/contracts";
import {
  candidateLabel,
  compatibilityLabel,
  contextMatches,
  jobSummary,
  stageLabel,
} from "../src/engineStatus";
import { installation, pollingError } from "../src/installation";
import InstallProgress from "../src/InstallProgress.vue";

const mocks = vi.hoisted(() => ({
  api: vi.fn<(url: string, options?: unknown) => Promise<unknown>>(),
  send: vi.fn<(...args: unknown[]) => Promise<unknown>>(),
  toast: vi.fn(),
  state: { user: null as { value: unknown } | null },
}));

vi.mock("../src/api/client", () => ({
  api: mocks.api,
  send: mocks.send,
  ApiError: class extends Error {
    constructor(
      public status: number,
      message: string,
    ) {
      super(message);
    }
  },
  engineStatusUrl: "admin/engine/status",
  engineCompatibilityUrl: "admin/engine/compatibility",
  installationCatalogUrl: "installation",
  installationJobUrl: "installation/job",
  installationCancelUrl: "installation/cancel",
  installationLocalUrl: "installation/local",
  size: (n: number) => n + " B",
  installationSubmitUrl: (action: string, version?: string, key?: string) => {
    const query: string[] = [];
    if (version) query.push("version=" + encodeURIComponent(version));
    if (key) query.push("idempotency_key=" + encodeURIComponent(key));
    return (
      "installation/" + action + (query.length ? "?" + query.join("&") : "")
    );
  },
}));

vi.mock("../src/state", async () => {
  const { ref: vueRef } = await import("vue");
  const user = vueRef(undefined);
  mocks.state.user = user;
  return {
    user,
    page: vueRef("home"),
    toast: mocks.toast,
    go: vi.fn(),
    dirty: vueRef(false),
    current: vueRef(undefined),
  };
});

const context = {
  platform_version: "0.0.2",
  mode: "isolated",
  database: "sqlite",
  os: "Darwin 24",
  feature_config: { embedding_model: "preflight-embed-384" },
};

const record = (
  over: Partial<EngineCompatibilityRecord> = {},
): EngineCompatibilityRecord => ({
  schema_version: 1,
  id: "r1",
  platform_version: "0.0.2",
  source_version: "1.0.0",
  target_version: "1.1.0",
  kind: "upgrade",
  mode: "isolated",
  database: "sqlite",
  os: "Darwin 24",
  feature_config: { embedding_model: "preflight-embed-384" },
  cross_version: true,
  verified: true,
  created_at: "2026-12-25T00:00:00Z",
  capabilities: [
    {
      name: "config_read",
      status: "passed",
      reason: null,
      evidence: {},
    },
    {
      name: "rerank",
      status: "not_applicable",
      reason: "reranker disabled",
      evidence: {},
    },
  ],
  evidence: {},
  ...over,
});

const environment = (
  over: Partial<EngineStatus["environment"]> = {},
): EngineStatus["environment"] => ({
  status: "legacy",
  pointer_present: false,
  pointer_valid: true,
  legacy: true,
  bundled: false,
  environment_id: null,
  version: "1.0.0",
  installed: true,
  warning: null,
  pinned_version: "1.1.0",
  sync_required: true,
  ...over,
});

const status = (over: Partial<EngineStatus> = {}): EngineStatus => ({
  installed_version: "1.0.0",
  pinned_version: "1.1.0",
  sync_required: true,
  auto_sync_enabled: false,
  selection_error: null,
  environment: environment(),
  maintenance: false,
  context,
  candidate_hint: "PyPI 可安装列表不等于已验证列表",
  job_id: null,
  ...over,
});

const catalog = (
  versions: string[] = ["1.1.0", "1.0.0"],
): InstallationCatalog => ({
  installed: true,
  version: "1.0.0",
  latest_version: versions[0] ?? null,
  versions,
  update_available: versions[0] === "1.1.0",
});

const job = (over: Partial<EngineJob> = {}): EngineJob => ({
  id: "job-1",
  action: "upgrade",
  target: "1.1.0",
  idempotency_key: null,
  status: "running",
  stage: "candidate_install",
  failed_stage: null,
  interrupted_stage: null,
  started_at: "2026-12-25T00:00:00Z",
  finished_at: null,
  version: null,
  previous_version: "1.0.0",
  candidate_version: "1.1.0",
  candidate_environment_id: null,
  compatibility_record_id: null,
  pointer_switched: false,
  maintenance: false,
  recovery: { status: "not_required", guidance: null, evidence: {} },
  error: null,
  event_count: 0,
  events: [],
  ...over,
});

enableAutoUnmount(afterEach);

let scope = effectScope();
beforeEach(() => {
  scope = effectScope();
  if (mocks.state.user)
    mocks.state.user.value = {
      id: "admin",
      email: "admin@example.com",
      is_admin: true,
    };
  installation.value = null;
  pollingError.value = false;
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
});

afterEach(() => {
  scope.stop();
  installation.value = null;
  pollingError.value = false;
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("兼容口径只在真实跨版本组合上显示已验证", () => {
  expect(compatibilityLabel(record())).toBe("已验证");
  expect(
    compatibilityLabel(
      record({
        cross_version: false,
        source_version: "1.0.0",
        target_version: "1.0.0",
      }),
    ),
  ).toBe("跨版本未验证");
  expect(compatibilityLabel(record({ verified: false }))).toBe("未验证");
  expect(
    compatibilityLabel(record({ kind: "first_install", source_version: null })),
  ).toBe("未验证");
  expect(
    compatibilityLabel(
      record({
        capabilities: [
          {
            name: "vector_search",
            status: "failed",
            reason: "timeout",
            evidence: {},
          },
        ],
      }),
    ),
  ).toBe("未验证");
});

it("候选版本标注未验证与跨版本未验证，不把可安装列表当已验证", () => {
  expect(contextMatches(record(), undefined)).toBe(false);
  expect(candidateLabel("1.1.0", null, [record()], context)).toBe("未验证");
  expect(candidateLabel("1.0.0", "1.0.0", [record()], context)).toBe(
    "跨版本未验证",
  );
  expect(candidateLabel("1.1.0", "1.0.0", [], context)).toBe("未验证");
  expect(candidateLabel("1.1.0", "1.0.0", [record()], context)).toBe("已验证");
  expect(
    candidateLabel("1.1.0", "1.0.0", [record({ mode: "shared" })], context),
  ).toBe("未验证");
  expect(
    candidateLabel(
      "1.1.0",
      "1.0.0",
      [record({ database: "postgres" })],
      context,
    ),
  ).toBe("未验证");
  expect(candidateLabel("1.1.0", "1.0.0", [record()], undefined)).toBe(
    "未验证",
  );
});

it("阶段、失败阶段、自动恢复与维护阻断有明确文案", async () => {
  expect(stageLabel("backup_verification")).toContain("备份核验");
  installation.value = job({ stage: "candidate_install" });
  const progress = mount(InstallProgress);
  expect(progress.text()).toContain("候选安装");
  progress.unmount();

  installation.value = job({
    status: "failed",
    stage: "backup_verification",
    failed_stage: "backup_verification",
    error: "recovery_point_unavailable",
  });
  const failed = mount(InstallProgress);
  expect(failed.text()).toContain("失败阶段");
  expect(failed.text()).toContain("备份核验");
  expect(failed.text()).toContain("禁止执行有迁移风险的切换");
  failed.unmount();

  installation.value = job({
    status: "rolled_back",
    stage: "rolled_back",
    failed_stage: "business_verification",
    version: "1.0.0",
    recovery: {
      status: "restored",
      guidance:
        "业务复验未通过，已自动恢复切换前的引擎版本、配置、数据库和项目文件。",
      evidence: {},
    },
  });
  const rolled = mount(InstallProgress);
  expect(rolled.text()).toContain("业务复验失败，已自动恢复");
  expect(rolled.text()).toContain("已恢复到原版本");
  expect(rolled.text()).toContain("1.0.0");
  rolled.unmount();

  installation.value = job({
    status: "maintenance_blocked",
    stage: "maintenance_blocked",
    failed_stage: "business_verification",
    maintenance: true,
    recovery: {
      status: "failed",
      guidance: "切换失败且无法完整恢复原引擎状态，平台已进入维护阻断。",
      evidence: {},
    },
  });
  const blocked = mount(InstallProgress);
  expect(blocked.text()).toContain("维护阻断");
  expect(blocked.text()).toContain("恢复失败");
  expect(blocked.text()).toContain("平台已进入维护阻断");
  expect(jobSummary(job({ status: "maintenance_blocked" }))).toBe("维护阻断");
  blocked.unmount();

  installation.value = job({
    status: "interrupted",
    stage: "interrupted",
    interrupted_stage: "capability_verification",
  });
  const interrupted = mount(InstallProgress);
  expect(interrupted.text()).toContain("任务已中断");
  expect(interrupted.text()).toContain("未自动重放安装、切换或迁移");
  interrupted.unmount();
});

it("管理员引擎页展示指针损坏告警、兼容记录与未验证口径", async () => {
  const Engine = (await import("../src/admin/Engine.vue")).default;
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/engine/status") {
      return status({
        environment: environment({
          status: "invalid_pointer",
          pointer_present: true,
          pointer_valid: false,
          legacy: false,
          bundled: false,
          environment_id: null,
          version: null,
          installed: false,
          warning: "活动引擎指针损坏或指向无效环境，已拒绝启动引擎。",
          sync_required: false,
        }),
        selection_error: "invalid_runtime_pointer",
      });
    }
    if (url === "admin/engine/compatibility") {
      return {
        invalid: false,
        records: [
          record({
            cross_version: false,
            source_version: "1.0.0",
            target_version: "1.0.0",
          }),
          record({
            id: "r2",
            kind: "first_install",
            source_version: null,
            target_version: "1.1.0",
          }),
        ],
      } satisfies EngineCompatibility;
    }
    if (url === "installation") return catalog();
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Engine);
  await flushPromises();
  const text = wrapper.text();
  expect(text).toContain("指针损坏");
  expect(text).toContain("活动引擎指针损坏");
  expect(text).toContain("PyPI 可安装列表 ≠ 已验证列表");
  expect(text).toContain("跨版本未验证");
  expect(text).toContain("未验证");
  expect(text).toContain("config_read");
  expect(text).toContain("rerank");
  expect(text).toContain("reranker disabled");
  expect(text).not.toContain("已验证 ·");
  const optionTexts = wrapper.findAll("option").map((item) => item.text());
  expect(optionTexts.join(" ")).toContain("跨版本未验证");
  expect(optionTexts.join(" ")).not.toContain("已验证");
});

it("空列表和加载中禁用提交，重复点击只提交一次", async () => {
  const Engine = (await import("../src/admin/Engine.vue")).default;
  let resolveCatalog!: (value: InstallationCatalog) => void;
  mocks.api.mockImplementation((url: string) => {
    if (url === "admin/engine/status") return Promise.resolve(status());
    if (url === "admin/engine/compatibility")
      return Promise.resolve({ invalid: false, records: [record()] });
    if (url === "installation") {
      return new Promise<InstallationCatalog>((resolve) => {
        resolveCatalog = resolve;
      });
    }
    return Promise.reject(new Error("unexpected " + url));
  });
  const wrapper = mount(Engine);
  await flushPromises();
  const button = wrapper.find("button.primary");
  expect(button.attributes("disabled")).toBeDefined();
  resolveCatalog(catalog([]));
  await flushPromises();
  expect(button.attributes("disabled")).toBeDefined();
  expect(wrapper.text()).toContain("暂无可用版本");
  wrapper.unmount();

  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/engine/status") return status();
    if (url === "admin/engine/compatibility")
      return { invalid: false, records: [record()] };
    if (url === "installation") return catalog();
    throw Error("unexpected " + url);
  });
  mocks.send.mockResolvedValue(job({ status: "running" }));
  const second = mount(Engine);
  await flushPromises();
  const submit = second.find("button.primary");
  expect(submit.attributes("disabled")).toBeUndefined();
  await submit.trigger("click");
  await submit.trigger("click");
  await flushPromises();
  expect(mocks.send).toHaveBeenCalledTimes(1);
  const call = mocks.send.mock.calls[0];
  expect(String(call?.[0])).toContain("installation/upgrade");
  const headers = call?.[3] as Record<string, string>;
  expect(headers["Idempotency-Key"]).toBeTruthy();
});

it("迟到响应和切换账号不会覆盖引擎页旧状态", async () => {
  const Engine = (await import("../src/admin/Engine.vue")).default;
  const resolvers: ((value: EngineStatus) => void)[] = [];
  mocks.api.mockImplementation((url: string) => {
    if (url === "admin/engine/status") {
      return new Promise<EngineStatus>((resolve) => {
        resolvers.push(resolve);
      });
    }
    if (url === "admin/engine/compatibility")
      return Promise.resolve({ invalid: false, records: [] });
    if (url === "installation") return Promise.resolve(catalog());
    return Promise.reject(new Error("unexpected " + url));
  });
  const wrapper = mount(Engine);
  await flushPromises();
  if (mocks.state.user)
    mocks.state.user.value = {
      id: "second-admin",
      email: "second@example.com",
      is_admin: true,
    };
  await flushPromises();
  const firstResolver = resolvers[0];
  expect(firstResolver).toBeDefined();
  firstResolver?.(
    status({
      installed_version: "9.9.9",
      environment: environment({
        status: "active",
        pointer_present: true,
        pointer_valid: true,
        legacy: false,
        bundled: false,
        environment_id: "00000000-0000-0000-0000-000000000000",
        version: "9.9.9",
        installed: true,
        warning: null,
      }),
    }),
  );
  await flushPromises();
  expect(wrapper.text()).not.toContain("9.9.9");
  wrapper.unmount();
});

it("后台任务失败和维护阻断仍由共享状态展示", () => {
  installation.value = job({
    status: "failed",
    stage: "capability_verification",
    failed_stage: "capability_verification",
    error: "preflight_unverified",
  });
  const failed = mount(InstallProgress);
  expect(failed.text()).toContain("候选版本未通过兼容预检");
  failed.unmount();
  installation.value = job({
    status: "maintenance_blocked",
    stage: "maintenance_blocked",
    maintenance: true,
  });
  const blocked = mount(InstallProgress);
  expect(blocked.text()).toContain("维护阻断中");
  expect(blocked.find("section.job").classes()).toContain(
    "maintenance_blocked",
  );
});

const platformData = (
  memory: Partial<
    EngineStatus["environment"] & {
      installed: boolean;
      version: string | null;
      latest_version: string | null;
      versions: string[];
      update_available: boolean;
      selection_error: string | null;
      pinned_version: string;
      sync_required: boolean;
      maintenance: boolean;
      environment: EngineStatus["environment"];
    }
  > = {},
) => {
  const {
    installed,
    version,
    latest_version,
    versions,
    update_available,
    selection_error,
    pinned_version,
    sync_required,
    maintenance,
    environment: env,
    ...environmentOverrides
  } = memory;
  const readyEnvironment = environment({
    status: "bundled",
    bundled: true,
    legacy: false,
    installed: true,
    version: "1.1.0",
    pinned_version: "1.1.0",
    sync_required: false,
    ...environmentOverrides,
  });
  return {
    users: 2,
    workspaces: 2,
    projects: 3,
    unavailable_projects: 0,
    notes: 5,
    storage_bytes: 2048,
    vectors: { ready: 1, total: 4, available: true },
    basic_memory: {
      installed: installed ?? true,
      version: version ?? "1.1.0",
      latest_version: latest_version ?? "1.1.0",
      versions: versions ?? ["1.1.0"],
      update_available: update_available ?? false,
      selection_error: selection_error ?? null,
      pinned_version: pinned_version ?? "1.1.0",
      sync_required: sync_required ?? false,
      environment: env ?? readyEnvironment,
      maintenance: maintenance ?? false,
    },
  };
};

it("平台概览就绪态完全只读，仅展示内置引擎与锁定版本", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview") return platformData();
    if (url === "installation/job") return null;
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Platform);
  await flushPromises();
  const text = wrapper.text();
  expect(text).toContain("平台概览");
  expect(text).toContain("1.1.0");
  expect(text).toContain("内置引擎");
  expect(text).toContain("环境来源");
  expect(text).not.toContain("需同步至平台锁定版本");
  expect(text).not.toContain("引擎管理");
  expect(text).not.toContain("立即同步引擎");
  expect(text).not.toContain("重试同步");
  expect(wrapper.find("select").exists()).toBe(false);
  const buttons = wrapper.findAll("button").map((item) => item.text());
  expect(buttons.join(" ")).not.toContain("同步");
  expect(buttons.join(" ")).not.toContain("取消");
  wrapper.unmount();
});

it("平台概览已就绪时即使残留旧失败任务也不再展示重试同步按钮", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;
  installation.value = job({
    status: "failed",
    stage: "candidate_install",
    failed_stage: "candidate_install",
    error: "cancelled",
  });
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview") return platformData();
    if (url === "installation/job") return installation.value;
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Platform);
  await flushPromises();
  const buttons = wrapper.findAll("button").map((item) => item.text());
  expect(buttons.join(" ")).not.toContain("重试同步");
  expect(buttons.join(" ")).not.toContain("立即同步引擎");
  wrapper.unmount();
});

it("平台概览对待同步与失败态提供锁定版本重试按钮且不传版本", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview")
      return platformData({
        version: "1.0.0",
        installed: true,
        pinned_version: "1.1.0",
        sync_required: true,
        environment: environment({
          status: "legacy",
          bundled: false,
          version: "1.0.0",
          pinned_version: "1.1.0",
          sync_required: true,
        }),
      });
    if (url === "installation/job") return installation.value;
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Platform);
  await flushPromises();
  installation.value = job({
    status: "failed",
    stage: "candidate_install",
    failed_stage: "candidate_install",
    error: "network",
  });
  await flushPromises();
  const text = wrapper.text();
  expect(text).toContain("当前版本");
  expect(text).toContain("1.0.0");
  expect(text).toContain("平台锁定版本");
  expect(text).toContain("需同步至平台锁定版本");
  expect(text).toContain("重试同步");
  expect(text).not.toContain("引擎管理");
  mocks.send.mockResolvedValue(
    job({ status: "succeeded", stage: "completed", version: "1.1.0" }),
  );
  const submit = wrapper.find("button.primary");
  expect(submit.text()).toContain("重试同步");
  await submit.trigger("click");
  await flushPromises();
  expect(mocks.send).toHaveBeenCalledTimes(1);
  const call = mocks.send.mock.calls[0];
  const url = String(call?.[0]);
  expect(url).toContain("installation/upgrade");
  expect(url).not.toContain("version=");
  expect(url).toContain("idempotency_key=");
  const headers = call?.[3] as Record<string, string>;
  expect(headers["Idempotency-Key"]).toBeTruthy();
  wrapper.unmount();
});

it("平台概览仅在候选安装阶段提供取消，并刷新终态概览", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;
  let overviewCalls = 0;
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview") {
      overviewCalls += 1;
      return platformData({
        version: "1.0.0",
        sync_required: true,
        environment: environment({
          status: "legacy",
          bundled: false,
          version: "1.0.0",
          sync_required: true,
        }),
      });
    }
    if (url === "installation/job") return installation.value;
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Platform);
  await flushPromises();
  expect(overviewCalls).toBe(1);
  installation.value = job({
    status: "running",
    stage: "candidate_install",
    target: "1.1.0",
    maintenance: false,
  });
  await flushPromises();
  expect(wrapper.text()).toContain("取消");
  mocks.send.mockResolvedValue(
    job({
      status: "failed",
      stage: "candidate_install",
      failed_stage: "candidate_install",
      error: "cancelled",
    }),
  );
  await wrapper
    .findAll("button")
    .find((item) => item.text().includes("取消"))
    ?.trigger("click");
  await flushPromises();
  expect(mocks.send).toHaveBeenCalledWith("installation/cancel", "POST");
  expect(installation.value?.error).toBe("cancelled");
  expect(mocks.toast).toHaveBeenCalledWith("安装任务已取消，可随时重新同步");
  await flushPromises();
  expect(overviewCalls).toBeGreaterThanOrEqual(2);
  wrapper.unmount();

  const blocked = mount(Platform);
  await flushPromises();
  installation.value = job({
    status: "running",
    stage: "backup_verification",
    maintenance: true,
  });
  await flushPromises();
  expect(blocked.text()).toContain("维护窗口");
  expect(blocked.findAll("button").map((item) => item.text())).not.toContain(
    "取消",
  );
  blocked.unmount();
});

it("共享引擎设置页保留共享引擎维护入口", async () => {
  const Settings = (await import("../src/Settings.vue")).default;
  if (mocks.state.user)
    mocks.state.user.value = {
      id: "admin",
      email: "admin@example.com",
      is_admin: true,
      shared_engine: true,
    };
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/engine/setup/config")
      return {
        schema: {},
        overrides: [],
        editable_settings: {},
        reranker_api_base: null,
        reranker_api_key_configured: false,
      };
    if (url === "admin/engine/setup/embedding")
      return {
        configured: true,
        provider: "fastembed",
        model: "bge",
        key_saved: false,
      };
    if (url === "admin/engine/vector-job")
      return {
        job: null,
        vectors: { ready: 0, total: 0, pending: 0, available: true },
        running: true,
        sync_pending: false,
      };
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Settings);
  await flushPromises();
  const text = wrapper.text();
  expect(text).toContain("共享引擎设置");
  expect(text).toContain("重启共享引擎");
  expect(text).toContain("全部重建");
  wrapper.unmount();
});

it("管理后台侧边栏不再展示引擎管理入口", async () => {
  const AdminLayout = (await import("../src/admin/AdminLayout.vue")).default;
  if (mocks.state.user)
    mocks.state.user.value = {
      id: "admin",
      email: "admin@example.com",
      is_admin: true,
      shared_engine: true,
    };
  const wrapper = mount(AdminLayout, {
    global: { stubs: { RouterView: true } },
  });
  const text = wrapper.text();
  expect(text).toContain("平台概览");
  expect(text).toContain("共享引擎设置");
  expect(text).toContain("平台升级");
  expect(text).not.toContain("引擎管理");
  wrapper.unmount();
});
