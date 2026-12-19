import { effectScope } from "vue";
import { beforeEach, afterEach, it, expect, vi } from "vitest";
import * as client from "../src/api/client";
import * as state from "../src/state";
import {
  monitorUpdates,
  poll,
  submitInstall,
  submitRollback,
  updateJob,
  updating,
} from "../src/updates";

const running = {
  id: "job-1",
  action: "install" as const,
  target: "0.2.0",
  status: "running" as const,
  started_at: "2026-01-01T00:00:00Z",
  finished_at: null,
  version: null,
  error: null,
  stages: [],
};
const done = { ...running, status: "succeeded" as const, version: "0.2.0" };

let scope = effectScope();
beforeEach(() => {
  scope = effectScope();
  vi.useFakeTimers();
  vi.stubGlobal("window", globalThis);
  state.user.value = { id: "u", email: "u@example.org", is_admin: true };
});
afterEach(() => {
  scope.stop();
  state.user.value = undefined;
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("普通账号不会发起升级轮询", async () => {
  state.user.value!.is_admin = false;
  const call = vi.spyOn(client, "api");
  scope.run(monitorUpdates);
  await vi.advanceTimersByTimeAsync(0);
  expect(call).not.toHaveBeenCalled();
});

it("管理员轮询恢复任务并在完成后提示", async () => {
  const notify = vi.spyOn(state, "toast").mockImplementation(() => {});
  const call = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce(running)
    .mockResolvedValueOnce(done)
    .mockResolvedValue(null);
  scope.run(monitorUpdates);
  await vi.advanceTimersByTimeAsync(0);
  expect(updateJob.value?.status).toBe("running");
  expect(updating.value).toBe(true);
  await vi.advanceTimersByTimeAsync(1000);
  expect(updateJob.value?.status).toBe("succeeded");
  expect(updating.value).toBe(false);
  expect(notify).toHaveBeenCalled();
  expect(call.mock.calls.map(([path]) => path)).toEqual([
    "admin/update/job",
    "admin/update/job",
  ]);
});

it("提交升级带版本号，重复提交只发一次", async () => {
  let polls = 0;
  vi.spyOn(client, "api").mockImplementation(async () => {
    polls++;
    return polls === 1 ? null : running;
  });
  const post = vi.spyOn(client, "send").mockResolvedValue(running);
  scope.run(monitorUpdates);
  await vi.advanceTimersByTimeAsync(0);
  const first = submitInstall("0.2.0");
  const second = submitInstall("0.2.0");
  await expect(first).resolves.toBeUndefined();
  await expect(second).resolves.toBeUndefined();
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith(
    "admin/update/install?version=0.2.0",
    "POST",
  );
  expect(updateJob.value?.status).toBe("running");
});

it("任务冲突给出可读提示，回滚带上目标版本", async () => {
  vi.spyOn(client, "api").mockResolvedValue(null);
  const post = vi
    .spyOn(client, "send")
    .mockRejectedValueOnce(new client.ApiError(409, "升级任务正在进行中。"));
  scope.run(monitorUpdates);
  await vi.advanceTimersByTimeAsync(0);
  await expect(submitInstall()).rejects.toThrow("已有升级任务");
  post.mockResolvedValueOnce(running);
  await submitRollback("0.1.0");
  expect(post).toHaveBeenLastCalledWith(
    "admin/update/rollback?version=0.1.0",
    "POST",
  );
});

it("切换账号后丢弃旧响应", async () => {
  let resolve!: (result: unknown) => void;
  vi.spyOn(client, "api")
    .mockResolvedValueOnce(running)
    .mockReturnValueOnce(new Promise((r) => (resolve = r)))
    .mockResolvedValue(null);
  scope.run(monitorUpdates);
  await vi.advanceTimersByTimeAsync(0);
  state.user.value = undefined;
  resolve(done);
  await vi.advanceTimersByTimeAsync(1000);
  expect(updateJob.value).toBeNull();
  await poll();
});
