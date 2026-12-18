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
  status: "running",
  started_at: "2026-12-17T12:00:00Z",
  finished_at: null,
  version: null,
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
  const get = vi
    .spyOn(client, "api")
    .mockRejectedValueOnce(Error("offline"))
    .mockResolvedValueOnce(running);
  await poll();
  expect(pollingError.value).toBe(true);
  await vi.advanceTimersByTimeAsync(5000);
  expect(get).toHaveBeenCalledTimes(2);
  expect(installing.value).toBe(true);
});
