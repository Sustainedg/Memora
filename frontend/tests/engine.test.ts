// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { effectScope } from "vue";
import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import type {
  EngineCompatibilityRecord,
  EngineJob,
  EngineStatus,
} from "../src/api/contracts";
import {
  candidateLabel,
  compatibilityLabel,
  contextMatches,
  jobSummary,
  stageLabel,
} from "../src/engineStatus";
import { installation, poll, pollingError } from "../src/installation";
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
  installationLocalUrl: "installation/local",
  size: (n: number) => n + " B",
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
  pointer_version: null,
  sync_required: true,
  version_incompatible: false,
  ...over,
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

it("引擎旧选版页已移除，后台只保留只读状态展示", async () => {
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
  expect(wrapper.text()).not.toContain("引擎管理");
  wrapper.unmount();
});

it("只读任务查询在网络错误时仅重新获取状态，不发安装写请求", async () => {
  mocks.send.mockResolvedValue(job({ status: "succeeded" }));
  mocks.api
    .mockRejectedValueOnce(Error("offline"))
    .mockResolvedValueOnce({ ...job(), status: "running", event_count: 2 });
  installation.value = job({ status: "running" });
  await poll();
  expect(pollingError.value).toBe(true);
  const progress = mount(InstallProgress);
  const retry = progress
    .findAll("button")
    .find((item) => item.text().includes("重新获取状态"));
  expect(retry).toBeDefined();
  await retry?.trigger("click");
  await flushPromises();
  expect(pollingError.value).toBe(false);
  expect(installation.value?.event_count).toBe(2);
  expect(mocks.send).not.toHaveBeenCalled();
  progress.unmount();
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
      job_id: string | null;
      job_status: string | null;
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
    job_id,
    job_status,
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
      job_id: job_id ?? "job-1",
      job_status: job_status ?? "running",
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
  expect(text).toContain("job-1");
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

it("平台概览对待同步与失败态只展示说明和任务 ID，不提供写操作", async () => {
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
  expect(text).toContain("需要同步至平台锁定版本");
  expect(text.match(/需要同步至平台锁定版本/g)?.length).toBe(1);
  expect(text).toContain("联系部署维护人员");
  expect(text).toContain("job-1");
  expect(text).not.toContain("引擎管理");
  expect(text).not.toContain("重试同步");
  expect(text).not.toContain("立即同步引擎");
  const buttons = wrapper.findAll("button").map((item) => item.text());
  expect(buttons.join(" ")).not.toContain("同步");
  expect(buttons.join(" ")).not.toContain("取消");
  expect(mocks.send).not.toHaveBeenCalled();
  wrapper.unmount();
});

it("平台概览运行中只展示进度与任务 ID，不提供取消，终态自动刷新概览", async () => {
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
  expect(wrapper.text()).toContain("job-1");
  expect(wrapper.text()).toContain("候选安装");
  const buttonText = wrapper
    .findAll("button")
    .map((item) => item.text())
    .join(" ");
  expect(buttonText).not.toContain("取消");
  expect(buttonText).not.toContain("同步");
  installation.value = job({
    status: "failed",
    stage: "candidate_install",
    failed_stage: "candidate_install",
    error: "cancelled",
  });
  await flushPromises();
  expect(overviewCalls).toBeGreaterThanOrEqual(2);
  expect(installation.value?.error).toBe("cancelled");
  expect(wrapper.text()).toContain("联系部署维护人员");
  expect(mocks.send).not.toHaveBeenCalled();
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

it("平台概览维护阻断与指针损坏时提示保留现场且不提供强制继续", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview")
      return platformData({
        maintenance: true,
        selection_error: "invalid_runtime_pointer",
        environment: environment({
          status: "invalid_pointer",
          pointer_present: true,
          pointer_valid: false,
          warning: "活动引擎指针损坏或指向无效环境，已拒绝启动引擎。",
        }),
      });
    if (url === "installation/job")
      return job({
        status: "maintenance_blocked",
        stage: "maintenance_blocked",
        maintenance: true,
      });
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Platform);
  await flushPromises();
  const text = wrapper.text();
  expect(text).toContain("保留恢复现场");
  expect(text).toContain("联系部署维护人员");
  expect(text).not.toContain("强制继续");
  expect(text).not.toContain("立即同步引擎");
  expect(mocks.send).not.toHaveBeenCalled();
  wrapper.unmount();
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

it("平台概览区分运行中维护窗口、阻断与未知维护状态，不输出矛盾恢复指引", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;

  // 1) Running maintenance window: wait & writes paused, never restore-backup or blocked
  installation.value = job({
    status: "running",
    stage: "business_verification",
    maintenance: true,
    recovery: { status: "verified", guidance: null, evidence: {} },
  });
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview")
      return platformData({
        version: "1.1.0",
        installed: true,
        sync_required: false,
        maintenance: true,
        job_status: "running",
        environment: environment({
          status: "active",
          bundled: false,
          version: "1.1.0",
          sync_required: false,
        }),
      });
    if (url === "installation/job") return installation.value;
    throw Error("unexpected " + url);
  });
  const live = mount(Platform);
  await flushPromises();
  expect(live.text()).toContain("维护窗口");
  expect(live.text()).not.toContain("按服务器备份恢复");
  expect(live.text()).not.toContain("维护阻断中");
  expect(live.text()).not.toContain("需同步至平台锁定版本");
  live.unmount();

  // 2) Maintenance blocked with pointer conflict: preserve site & show specific guidance
  const conflictGuidance =
    "切换或恢复期间检测到无法确认归属的引擎指针变化，已保留当前指针、恢复点和候选现场并进入维护阻断。请人工核对当前指针与恢复点，不要自动覆盖、删除或重放。";
  installation.value = job({
    status: "maintenance_blocked",
    stage: "maintenance_blocked",
    maintenance: true,
    recovery: { status: "blocked", guidance: conflictGuidance, evidence: {} },
  });
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview")
      return platformData({
        version: null,
        installed: false,
        sync_required: true,
        maintenance: true,
        job_status: "maintenance_blocked",
        environment: environment({
          status: "missing",
          bundled: false,
          version: null,
          installed: false,
          sync_required: true,
        }),
      });
    if (url === "installation/job") return installation.value;
    throw Error("unexpected " + url);
  });
  const blocked = mount(Platform);
  await flushPromises();
  expect(blocked.text()).toContain("保留恢复现场");
  expect(blocked.text()).toContain("请人工核对当前指针与恢复点");
  expect(blocked.text()).not.toContain("按服务器备份恢复后");
  expect(blocked.text()).not.toContain("需同步至平台锁定版本");
  blocked.unmount();

  // 3) Unknown maintenance state before job GET returns: read-only verify hint via job_status
  installation.value = null;
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview")
      return platformData({
        version: "1.1.0",
        installed: true,
        sync_required: false,
        maintenance: true,
        job_status: "failed",
        environment: environment({
          status: "active",
          bundled: false,
          version: "1.1.0",
          sync_required: false,
        }),
      });
    if (url === "installation/job") return null;
    throw Error("unexpected " + url);
  });
  const unknown = mount(Platform);
  await flushPromises();
  expect(unknown.text()).toContain("任务结果暂不可判定");
  expect(unknown.text()).not.toContain("按服务器备份恢复后");
  expect(unknown.text()).not.toContain("需要同步至平台锁定版本");
  unknown.unmount();
});

it("高版本不兼容指针不提示同步，并区分当前版本与指针记录版本", async () => {
  const Platform = (await import("../src/admin/Platform.vue")).default;
  installation.value = job({
    status: "failed",
    stage: "candidate_install",
    error: "version_incompatible",
  });
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/overview")
      return platformData({
        version: null,
        installed: false,
        pinned_version: "1.1.0",
        sync_required: false,
        environment: environment({
          status: "missing",
          bundled: false,
          pointer_present: true,
          pointer_valid: true,
          version: null,
          pointer_version: "1.2.0",
          pinned_version: "1.1.0",
          sync_required: false,
          version_incompatible: true,
          warning:
            "持久指针记录的引擎版本高于平台锁定版本，已拒绝自动同步和降级。",
        }),
      });
    if (url === "installation/job") return installation.value;
    throw Error("unexpected " + url);
  });
  const wrapper = mount(Platform);
  await flushPromises();
  const text = wrapper.text();
  expect(text).toContain("已拒绝自动同步和降级");
  expect(text).toContain("指针记录版本");
  expect(text).toContain("1.2.0");
  expect(text).not.toContain("需同步至平台锁定版本");
  expect(text).not.toContain("需要同步至平台锁定版本");
  wrapper.unmount();
});

it("中断任务只读层适配历史请重新提交提示，无版本显示版本未记录", () => {
  installation.value = job({
    status: "interrupted",
    stage: "interrupted",
    interrupted_stage: "capability_verification",
    version: null,
    target: null,
    recovery: {
      status: "not_required",
      guidance:
        "任务在进入备份与切换窗口前中断，原运行环境未改变；未自动重试，请重新提交。",
      evidence: {},
    },
  });
  const wrapper = mount(InstallProgress);
  const text = wrapper.text();
  expect(text).toContain("版本未记录");
  expect(text).not.toContain("最新稳定版");
  expect(text).not.toContain("请重新提交");
  expect(text).toContain("请联系部署维护人员处理");
  wrapper.unmount();
});

it("共享引擎维护按钮在维护或阻断期间禁用且不发写请求，解除后恢复可操作", async () => {
  const SharedMaintenance = (await import("../src/admin/SharedMaintenance.vue"))
    .default;
  if (mocks.state.user)
    mocks.state.user.value = {
      id: "admin",
      email: "admin@example.com",
      is_admin: true,
      shared_engine: true,
    };
  mocks.api.mockImplementation(async (url: string) => {
    if (url === "admin/engine/vector-job")
      return {
        job: null,
        vectors: { ready: 0, total: 0, pending: 0, available: true },
        running: true,
        sync_pending: false,
      };
    throw Error("unexpected " + url);
  });
  installation.value = job({
    status: "maintenance_blocked",
    stage: "maintenance_blocked",
    maintenance: true,
  });
  const wrapper = mount(SharedMaintenance);
  await flushPromises();
  const labels = ["补齐向量", "全部重建", "重启共享引擎"];
  for (const label of labels) {
    const btn = wrapper.findAll("button").find((item) => item.text() === label);
    expect(btn?.attributes("disabled")).toBeDefined();
    await btn?.trigger("click");
  }
  expect(wrapper.text()).toContain("暂时禁用共享引擎维护操作");
  expect(mocks.send).not.toHaveBeenCalled();

  installation.value = job({
    status: "succeeded",
    stage: "completed",
    maintenance: false,
  });
  await flushPromises();
  for (const label of labels) {
    const btn = wrapper.findAll("button").find((item) => item.text() === label);
    expect(btn?.attributes("disabled")).toBeUndefined();
  }
  wrapper.unmount();
});
