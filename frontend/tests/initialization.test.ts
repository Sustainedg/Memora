import { effectScope } from "vue";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as client from "../src/api/client";
import { useInitialization, type WizardData } from "../src/initialization";

const data: WizardData = {
  email: "admin@example.org",
  password: "temporary-password",
  model: "zh",
  postgres: null,
  rerank: false,
};
let scope = effectScope();
beforeEach(() => {
  scope = effectScope();
  vi.useFakeTimers();
});
afterEach(() => {
  scope.stop();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("初始化提交互斥，服务切换时断网会重试并进入正式平台", async () => {
  const api = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce({ status: "new" })
    .mockResolvedValueOnce({ id: "one" })
    .mockRejectedValueOnce(Error())
    .mockResolvedValueOnce({ status: "ready" });
  const ready = vi.fn();
  const wizard = scope.run(() => useInitialization(ready))!;
  await vi.advanceTimersByTimeAsync(0);
  await Promise.all([wizard.submit(data, ""), wizard.submit(data, "")]);
  expect(api).toHaveBeenCalledTimes(3);
  expect(wizard.busy.value).toBe(true);
  await vi.advanceTimersByTimeAsync(1800);
  expect(ready).toHaveBeenCalledOnce();
});
it("刷新恢复，后台失败后允许重试，离开后丢弃旧响应", async () => {
  let resolve!: (data: unknown) => void;
  const api = vi
    .spyOn(client, "api")
    .mockResolvedValueOnce({ status: "running", id: "old" })
    .mockResolvedValueOnce({ status: "database", id: "old" })
    .mockReturnValueOnce(new Promise((r) => (resolve = r)));
  const ready = vi.fn();
  const wizard = scope.run(() => useInitialization(ready))!;
  await vi.advanceTimersByTimeAsync(0);
  expect(wizard.busy.value).toBe(true);
  await vi.advanceTimersByTimeAsync(800);
  expect(wizard.error.value).toContain("数据库");
  expect(wizard.busy.value).toBe(false);
  const submission = wizard.submit(data, "");
  scope.stop();
  resolve({ id: "new" });
  await submission;
  expect(api).toHaveBeenCalledTimes(3);
  expect(ready).not.toHaveBeenCalled();
});
