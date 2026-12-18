import { computed, ref, watch, onBeforeUnmount } from "vue";
import { api, send, ApiError } from "./api/client";
import { user, page, toast } from "./state";

export type Job = {
  id: string;
  status: "running" | "succeeded" | "failed" | "interrupted";
  started_at: string;
  finished_at: string | null;
  version: string | null;
  target: string | null;
  error: string | null;
  event_count: number;
  events: {
    at: string;
    stage: string;
    package: string;
    completed: number;
    total: number;
  }[];
};
export const installation = ref<Job | null>(null);
export const installing = computed(
  () => installation.value?.status === "running",
);
export const pollingError = ref(false);
export const submitting = ref(false);
let timer: number | undefined,
  sequence = 0;
let controller: AbortController | undefined;
function stop() {
  sequence++;
  window.clearTimeout(timer);
  controller?.abort();
}
function accept(job: Job | null) {
  const prior = installation.value;
  installation.value = job;
  pollingError.value = false;
  if (prior?.status === "running" && job && job.status !== "running") {
    toast(
      job.status === "succeeded"
        ? "引擎已安装 · " + job.version
        : "安装未完成，请查看后台引擎管理",
    );
  }
}
export async function poll() {
  stop();
  if (!user.value?.is_admin) return;
  const ticket = sequence;
  controller = new AbortController();
  const deadline = window.setTimeout(() => {
    if (ticket === sequence) controller?.abort();
  }, 6000);
  try {
    const job = await api<Job | null>("installation/job", {
      signal: controller.signal,
      cache: "no-store",
    });
    if (ticket === sequence) accept(job);
  } catch {
    if (ticket === sequence) pollingError.value = true;
  } finally {
    window.clearTimeout(deadline);
    if (
      ticket === sequence &&
      user.value &&
      (installing.value || page.value === "versions" || pollingError.value)
    )
      timer = window.setTimeout(
        poll,
        pollingError.value ? 5000 : installing.value ? 1000 : 10000,
      );
  }
}
export function monitorInstallation() {
  watch(
    user,
    (account) => {
      stop();
      installation.value = null;
      pollingError.value = false;
      submitting.value = false;
      if (account?.is_admin) void poll();
    },
    { immediate: true, flush: "sync" },
  );
  watch(page, (p) => {
    if (p === "versions") void poll();
  });
  onBeforeUnmount(stop);
}
export async function submitInstall(target: string, upgrade: boolean) {
  if (!user.value?.is_admin || installing.value || submitting.value || !target)
    return;
  const account = user.value;
  submitting.value = true;
  try {
    const job = await send<Job>(
      "installation/" +
        (upgrade ? "upgrade" : "install") +
        "?version=" +
        encodeURIComponent(target),
      "POST",
    );
    if (user.value === account) accept(job);
  } catch (e) {
    if (e instanceof ApiError && e.status === 409)
      throw Error("已有安装任务，已切换到当前进度");
    throw e;
  } finally {
    if (user.value === account) {
      submitting.value = false;
      void poll();
    }
  }
}
