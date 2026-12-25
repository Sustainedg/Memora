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
import { installation } from "../src/installation";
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
  installationSubmitUrl: (action: string, version: string, key?: string) =>
    "installation/" +
    action +
    "?version=" +
    encodeURIComponent(version) +
    (key ? "&idempotency_key=" + encodeURIComponent(key) : ""),
}));

vi.mock("../src/state", async () => {
  const { ref: vueRef } = await import("vue");
  const user = vueRef(undefined);
  mocks.state.user = user;
  return {
    user,
    page: vueRef("versions"),
    toast: mocks.toast,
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

const status = (over: Partial<EngineStatus> = {}): EngineStatus => ({
  installed_version: "1.0.0",
  selection_error: null,
  environment: {
    status: "legacy",
    pointer_present: false,
    pointer_valid: true,
    legacy: true,
    environment_id: null,
    version: "1.0.0",
    installed: true,
    warning: null,
  },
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
  vi.stubGlobal(
    "confirm",
    vi.fn(() => true),
  );
});

afterEach(() => {
  scope.stop();
  installation.value = null;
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
        environment: {
          status: "invalid_pointer",
          pointer_present: true,
          pointer_valid: false,
          legacy: false,
          environment_id: null,
          version: null,
          installed: false,
          warning: "活动引擎指针损坏或指向无效环境，已拒绝启动引擎。",
        },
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
      environment: {
        status: "active",
        pointer_present: true,
        pointer_valid: true,
        legacy: false,
        environment_id: "00000000-0000-0000-0000-000000000000",
        version: "9.9.9",
        installed: true,
        warning: null,
      },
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
