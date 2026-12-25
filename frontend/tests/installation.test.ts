import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as client from "../src/api/client";
import {
  installation,
  installing,
  poll,
  pollingError,
  submitInstall,
  type Job,
} from "../src/installation";
import { user } from "../src/state";

const running: Job = {
  id: "job-1",
  action: "upgrade",
  idempotency_key: null,
  status: "running",
  stage: "candidate_install",
  failed_stage: null,
  interrupted_stage: null,
  started_at: "2026-12-17T12:00:00Z",
  finished_at: null,
  version: null,
  previous_version: "1.0.0",
  candidate_version: "1.1.0",
  candidate_environment_id: null,
  compatibility_record_id: null,
  pointer_switched: false,
  maintenance: false,
  recovery: { status: "not_required", guidance: null, evidence: {} },
  target: "1.0",
  error: null,
  event_count: 0,
  events: [],
};

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("window", globalThis);
  user.value = { id: "first", email: "first@example.com", is_admin: true };
});

afterEach(() => {
  user.value = undefined;
  installation.value = null;
  pollingError.value = false;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it("从服务端恢复运行中的任务并持续更新进度", async () => {
  const request = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce(running)
    .mockResolvedValueOnce({ ...running, event_count: 3 });
  await poll();
  expect(request).toHaveBeenCalledWith(
    "installation/job",
    expect.objectContaining({ cache: "no-store" }),
  );
  expect(installing.value).toBe(true);
  await vi.advanceTimersByTimeAsync(1000);
  expect(installation.value?.event_count).toBe(3);
});

it("新一轮查询开始后丢弃迟到的旧响应", async () => {
  let finish!: (job: Job) => void;
  vi.spyOn(client, "api")
    .mockReturnValueOnce(
      new Promise<Job>((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce(null);
  const prior = poll();
  user.value = { id: "second", email: "second@example.com", is_admin: false };
  await poll();
  finish(running);
  await prior;
  expect(installation.value).toBeNull();
});

it("重复提交后接回已有任务", async () => {
  vi.spyOn(client, "send").mockRejectedValue(
    new client.ApiError(409, "conflict"),
  );
  vi.spyOn(client, "api").mockResolvedValue(running);
  await expect(submitInstall("1.0", false)).rejects.toThrow("已有安装任务");
  expect(installation.value?.id).toBe("job-1");
});

it("普通账号不会请求后台任务或提交安装", async () => {
  user.value = { id: "other", email: "other@example.com", is_admin: false };
  const get = vi.spyOn(client, "api"),
    post = vi.spyOn(client, "send");
  await poll();
  await submitInstall("1.0", false);
  expect(get).not.toHaveBeenCalled();
  expect(post).not.toHaveBeenCalled();
});
it("安装进度断网后继续查询而不重复提交", async () => {
  installation.value = running;
  const get = vi
    .spyOn(client, "api")
    .mockRejectedValueOnce(Error("offline"))
    .mockResolvedValueOnce({ ...running, event_count: 2 });
  await poll();
  expect(pollingError.value).toBe(true);
  // A network error is neither a task failure nor a success.
  expect(installation.value?.status).toBe("running");
  await vi.advanceTimersByTimeAsync(5000);
  expect(get).toHaveBeenCalledTimes(2);
  expect(installing.value).toBe(true);
  expect(installation.value?.event_count).toBe(2);
  expect(pollingError.value).toBe(false);
});

it("重复提交带幂等键，网络失败后重试复用同一个键且不会并发提交", async () => {
  const post = vi
    .spyOn(client, "send")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(running);
  vi.spyOn(client, "api")
    .mockResolvedValueOnce(null)
    .mockResolvedValue(running);
  await expect(submitInstall("1.1.0", true)).rejects.toThrow("offline");
  const firstKey = post.mock.calls[0]?.[3] as Record<string, string>;
  expect(firstKey["Idempotency-Key"]).toBeTruthy();
  expect(post.mock.calls[0]?.[0]).toContain("idempotency_key=");
  const first = submitInstall("1.1.0", true);
  const second = submitInstall("1.1.0", true);
  await Promise.all([first, second]);
  expect(post).toHaveBeenCalledTimes(2);
  const retryKey = post.mock.calls[1]?.[3] as Record<string, string>;
  expect(retryKey["Idempotency-Key"]).toBe(firstKey["Idempotency-Key"]);
  expect(installation.value?.id).toBe("job-1");
});

it("切换账号或退出登录时停止轮询并清空旧状态", async () => {
  const get = vi.spyOn(client, "api").mockResolvedValue(running);
  await poll();
  expect(installation.value?.id).toBe("job-1");
  user.value = { id: "second", email: "second@example.com", is_admin: true };
  await poll();
  expect(installation.value?.id).toBe("job-1");
  user.value = undefined;
  const callsBefore = get.mock.calls.length;
  await vi.advanceTimersByTimeAsync(20000);
  expect(get.mock.calls.length).toBe(callsBefore);
  // monitorInstallation clears state on account changes.
  const { monitorInstallation } = await import("../src/installation");
  const scope = (await import("vue")).effectScope();
  user.value = { id: "third", email: "third@example.com", is_admin: true };
  scope.run(monitorInstallation);
  await vi.advanceTimersByTimeAsync(0);
  user.value = undefined;
  await vi.advanceTimersByTimeAsync(0);
  expect(installation.value).toBeNull();
  expect(pollingError.value).toBe(false);
  scope.stop();
});
