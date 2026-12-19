import { computed, ref, watch, onBeforeUnmount } from "vue";
import { api, send, ApiError } from "./api/client";
import { user, page, toast } from "./state";

export type UpdateStage = { at: string; message: string };
export type UpdateJob = {
  id: string;
  action: "install" | "rollback";
  target: string | null;
  status: "running" | "succeeded" | "failed" | "interrupted";
  started_at: string;
  finished_at: string | null;
  version: string | null;
  error: string | null;
  stages: UpdateStage[];
};
export type Overview = {
  version: string;
  pointer: string | null;
  pointer_updated_at: string | null;
  installed: string[];
  pending_restart: boolean;
  job: UpdateJob | null;
};
export type Release = {
  tag: string;
  version: string;
  title: string;
  notes: string;
  published_at: string;
  asset_size: number;
};
export type Check = {
  current: string;
  latest: string | null;
  update_available: boolean;
  release: Release | null;
  installed: string[];
};

export const updateJob = ref<UpdateJob | null>(null);
export const updating = computed(() => updateJob.value?.status === "running");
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
function accept(job: UpdateJob | null) {
  const prior = updateJob.value;
  updateJob.value = job;
  pollingError.value = false;
  if (prior?.status === "running" && job && job.status !== "running") {
    toast(
      job.status === "succeeded"
        ? "平台已升级到 " + (job.version ?? "新版本") + "，正在重启"
        : "升级未完成，请查看平台升级页面",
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
    const job = await api<UpdateJob | null>("admin/update/job", {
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
      (updating.value || page.value === "updates" || pollingError.value)
    )
      timer = window.setTimeout(
        poll,
        pollingError.value ? 3000 : updating.value ? 1000 : 10000,
      );
  }
}
export function monitorUpdates() {
  watch(
    user,
    (account) => {
      stop();
      updateJob.value = null;
      pollingError.value = false;
      submitting.value = false;
      if (account?.is_admin) void poll();
    },
    { immediate: true, flush: "sync" },
  );
  watch(page, (p) => {
    if (p === "updates") void poll();
  });
  onBeforeUnmount(stop);
}
async function submit(url: string) {
  if (!user.value?.is_admin || updating.value || submitting.value) return;
  const account = user.value;
  submitting.value = true;
  try {
    const job = await send<UpdateJob>(url, "POST");
    if (user.value === account) accept(job);
  } catch (e) {
    if (e instanceof ApiError && e.status === 409)
      throw Error("已有升级任务，已切换到当前进度");
    throw e;
  } finally {
    if (user.value === account) {
      submitting.value = false;
      void poll();
    }
  }
}
export function submitInstall(version?: string) {
  return submit(
    "admin/update/install" +
      (version ? "?version=" + encodeURIComponent(version) : ""),
  );
}
export function submitRollback(version: string) {
  return submit("admin/update/rollback?version=" + encodeURIComponent(version));
}
export function submitRestart() {
  return submit("admin/update/restart");
}
