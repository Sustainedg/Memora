import { computed, ref, watch, onBeforeUnmount } from "vue";
import {
  api,
  send,
  ApiError,
  installationCancelUrl,
  installationJobUrl,
  installationSubmitUrl,
} from "./api/client";
import type { EngineJob } from "./api/contracts";
import { user, page, toast } from "./state";

export type Job = EngineJob;
export const installation = ref<Job | null>(null);
export const installing = computed(
  () => installation.value?.status === "running",
);
export const pollingError = ref(false);
export const submitting = ref(false);
export const cancelling = ref(false);
let timer: number | undefined,
  sequence = 0;
let controller: AbortController | undefined;
let pendingKey: { signature: string; key: string } | null = null;

function stop() {
  sequence++;
  window.clearTimeout(timer);
  controller?.abort();
}

function newKey() {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return (
    Date.now().toString(36) +
    "-" +
    Math.random().toString(36).slice(2) +
    Math.random().toString(36).slice(2)
  );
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
      toast("安装任务已取消，可随时重新同步");
    } else {
      toast("任务未完成，请查看平台概览");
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
      // last known server state and retry.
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
      submitting.value = false;
      cancelling.value = false;
      pendingKey = null;
      if (account?.is_admin) void poll();
    },
    { immediate: true, flush: "sync" },
  );
  watch(page, (p) => {
    if (p === "admin") void poll();
  });
  onBeforeUnmount(stop);
}

export async function submitInstall(target: string, upgrade: boolean) {
  if (!user.value?.is_admin || installing.value || submitting.value || !target)
    return;
  const account = user.value;
  const signature =
    account.id + ":" + (upgrade ? "upgrade" : "install") + ":" + target;
  if (!pendingKey || pendingKey.signature !== signature) {
    pendingKey = { signature, key: newKey() };
  }
  const key = pendingKey.key;
  submitting.value = true;
  try {
    const action = upgrade ? "upgrade" : "install";
    const job = await send<Job>(
      installationSubmitUrl(action, target, key),
      "POST",
      undefined,
      { "Idempotency-Key": key },
    );
    if (user.value === account) {
      pendingKey = null;
      accept(job);
    }
  } catch (e) {
    if (user.value === account && e instanceof ApiError && e.status === 409) {
      pendingKey = null;
      void poll();
      throw Error("已有安装任务，已切换到当前进度");
    }
    // Network or temporary server errors keep the same idempotency key so a
    // retry can never start a second switch.
    throw e;
  } finally {
    if (user.value === account) {
      submitting.value = false;
      void poll();
    }
  }
}

export async function submitSync(upgrade: boolean) {
  if (!user.value?.is_admin || installing.value || submitting.value) return;
  const account = user.value;
  const action = upgrade ? "upgrade" : "install";
  const signature = account.id + ":" + action + ":pinned";
  if (!pendingKey || pendingKey.signature !== signature) {
    pendingKey = { signature, key: newKey() };
  }
  const key = pendingKey.key;
  submitting.value = true;
  try {
    const job = await send<Job>(
      installationSubmitUrl(action, undefined, key),
      "POST",
      undefined,
      { "Idempotency-Key": key },
    );
    if (user.value === account) {
      pendingKey = null;
      accept(job);
    }
  } catch (e) {
    if (user.value === account && e instanceof ApiError && e.status === 409) {
      pendingKey = null;
      void poll();
      throw Error("已有同步任务，已切换到当前进度");
    }
    throw e;
  } finally {
    if (user.value === account) {
      submitting.value = false;
      void poll();
    }
  }
}

export async function cancelInstallation(): Promise<Job | null> {
  if (!user.value?.is_admin || cancelling.value) return null;
  const account = user.value;
  cancelling.value = true;
  try {
    const job = await send<Job>(installationCancelUrl, "POST");
    if (user.value === account) {
      accept(job);
      return job;
    }
    return null;
  } catch (e) {
    if (user.value === account) void poll();
    throw e;
  } finally {
    if (user.value === account) {
      cancelling.value = false;
      void poll();
    }
  }
}
