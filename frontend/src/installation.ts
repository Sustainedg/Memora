import { computed, ref, watch, onBeforeUnmount } from "vue";
import { api, installationJobUrl } from "./api/client";
import type { EngineJob } from "./api/contracts";
import { user, page, toast } from "./state";

export type Job = EngineJob;
export const installation = ref<Job | null>(null);
export const installing = computed(
  () => installation.value?.status === "running",
);
export const pollingError = ref(false);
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
    if (job.status === "succeeded") {
      toast("引擎已切换 · " + (job.version || job.target || ""));
    } else if (job.status === "rolled_back") {
      toast("业务复验失败，已自动恢复旧版本");
    } else if (job.status === "maintenance_blocked") {
      toast("切换失败且恢复未完成，平台处于维护阻断状态");
    } else if (job.error === "cancelled") {
      toast("任务已取消；请联系部署维护人员处理后续同步");
    } else {
      toast("任务未完成，请查看平台概览并联系部署维护人员");
    }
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
    const job = await api<Job | null>(installationJobUrl, {
      signal: controller.signal,
      cache: "no-store",
    });
    if (ticket === sequence) accept(job);
  } catch {
    if (ticket === sequence) {
      // A transport error never means the job failed or succeeded: keep the
      // last known server state and retry with a read-only status request.
      pollingError.value = true;
    }
  } finally {
    window.clearTimeout(deadline);
    if (
      ticket === sequence &&
      user.value &&
      (installing.value ||
        installation.value?.maintenance ||
        page.value === "admin" ||
        pollingError.value)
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
      if (account?.is_admin) void poll();
    },
    { immediate: true, flush: "sync" },
  );
  watch(page, (p) => {
    if (p === "admin") void poll();
  });
  onBeforeUnmount(stop);
}
