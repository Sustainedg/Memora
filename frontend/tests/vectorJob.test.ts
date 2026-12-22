import { effectScope } from "vue";
import { beforeEach, afterEach, it, expect, vi } from "vitest";
import * as client from "../src/api/client";
import { user, current } from "../src/state";
import { useVectorJob } from "../src/vectorJob";

const data = {
  job: { id: "a", status: "running" },
  vectors: { ready: 0, total: 56, pending: 56, available: true },
};
let scope = effectScope();
beforeEach(() => {
  scope = effectScope();
  vi.useFakeTimers();
  vi.stubGlobal("window", globalThis);
  user.value = { id: "u", email: "u@example.org", is_admin: false };
  current.value = {
    id: "p",
    name: "test",
    is_default: true,
    state: "active",
    visibility: "user_private",
    created_at: "2026-01-01",
    revision: 0,
  };
});
afterEach(() => {
  scope.stop();
  user.value = undefined;
  current.value = undefined;
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
it("刷新后恢复任务，断网重连，切换账户时丢弃旧响应", async () => {
  let resolve!: (result: unknown) => void;
  const get = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce(data)
    .mockRejectedValueOnce(Error())
    .mockReturnValueOnce(new Promise((r) => (resolve = r)))
    .mockResolvedValue({ ...data, job: null });
  const job = scope.run(useVectorJob)!;
  await vi.advanceTimersByTimeAsync(0);
  expect(job.busy.value).toBe(true);
  await job.submit(true);
  expect(get).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(2000);
  expect(job.error.value).toBeTruthy();
  expect(job.busy.value).toBe(true);
  await vi.advanceTimersByTimeAsync(2000);
  user.value = undefined;
  resolve(data);
  await vi.advanceTimersByTimeAsync(10000);
  expect(job.snapshot.value).toBeUndefined();
  expect(get).toHaveBeenCalledTimes(3);
  user.value = { id: "next", email: "b@example.org", is_admin: false };
  await vi.advanceTimersByTimeAsync(0);
  expect(job.snapshot.value?.job).toBeNull();
});
it("连续提交仅发送一次，提交后立即读取", async () => {
  const get = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce({ ...data, job: null })
    .mockResolvedValueOnce(data.job)
    .mockResolvedValue(data);
  const job = scope.run(useVectorJob)!;
  await vi.advanceTimersByTimeAsync(0);
  await Promise.all([job.submit(false), job.submit(false)]);
  expect(get).toHaveBeenCalledTimes(3);
  expect(job.busy.value).toBe(true);
});

it("共享维护不依赖个人项目，刷新恢复并在退出时停止", async () => {
  current.value = undefined;
  user.value!.is_admin = true;
  user.value!.shared_engine = true;
  const call = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce({ job: null, running: true })
    .mockResolvedValueOnce(data.job)
    .mockResolvedValue(data);
  const state = scope.run(() => useVectorJob(true))!;
  await vi.advanceTimersByTimeAsync(0);
  await Promise.all([state.submit(true), state.submit(true)]);
  await vi.advanceTimersByTimeAsync(0);
  expect(call.mock.calls.map(([path]) => path)).toEqual(
    Array(3).fill("admin/engine/vector-job"),
  );
  expect(state.busy.value).toBe(true);
  scope.stop();
  scope = effectScope();
  const restored = scope.run(() => useVectorJob(true))!;
  await vi.advanceTimersByTimeAsync(0);
  expect(restored.busy.value).toBe(true);
  user.value = undefined;
  await vi.advanceTimersByTimeAsync(10000);
  expect(restored.snapshot.value).toBeUndefined();
  expect(call).toHaveBeenCalledTimes(4);
});

it("重启和重建共用提交互斥与状态恢复", async () => {
  user.value!.is_admin = true;
  const task = { operation: "restart", status: "running", id: "restart-id" };
  const call = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce({ job: null, running: true })
    .mockResolvedValueOnce(task)
    .mockResolvedValue({ job: task, running: false });
  const job = scope.run(() => useVectorJob(true))!;
  await vi.advanceTimersByTimeAsync(0);
  await Promise.all([job.submit(false, true), job.submit(true)]);
  await vi.advanceTimersByTimeAsync(0);
  expect(call.mock.calls.map(([path]) => path)).toEqual([
    "admin/engine/vector-job",
    "admin/engine/restart",
    "admin/engine/vector-job",
  ]);
  expect(job.snapshot.value?.job?.operation).toBe("restart");
  expect(job.busy.value).toBe(true);
});
