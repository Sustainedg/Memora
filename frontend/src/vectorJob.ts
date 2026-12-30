import { ref, watch, computed } from "vue";
import { api } from "./api/client";
import { current, user } from "./state";
import type { DashboardSummary } from "./api/contracts";

export const stages = {
  configure: "保存已验证的设置",
  check: "验证模型连接与维度",
  registry: "登记工作区项目",
  index: "扫描笔记并生成向量",
  verify: "核对分块就绪数",
  restart: "恢复工作区引擎",
};
export const jobErrors: Record<string, string> = {
  dimension_mismatch: "模型输出维度与设置不符，请核对维度。",
  timeout: "操作超时，请检查网络和模型响应速度。",
  runtime_missing: "请联系部署维护人员检查或同步引擎。",
  storage: "请检查存储空间和目录权限。",
  check_failed: "请核对模型地址、密钥和模型名称。",
  configure_failed: "请检查配置文件权限和引擎状态。",
  registry_failed: "请确认项目目录和登记状态。",
  index_failed: "请检查模型配额和文件解析，再补齐向量。",
  verify_failed: "仍有未就绪分块，请检查笔记内容后重试。",
  restart_failed: "请尝试重启工作区引擎。",
};
type Job = {
  operation: "index" | "restart";
  error: string | null;
  recovery_failed: boolean;
  settings_applied: boolean;
  id: string;
  full: boolean;
  stage: keyof typeof stages;
  status: "running" | "succeeded" | "failed" | "interrupted";
  completed: number;
  total: number;
};
type Snapshot = {
  job: Job | null;
  vectors: DashboardSummary["vectors"];
  running: boolean;
  sync_pending: boolean;
};

export function useVectorJob(shared = false) {
  const endpoint = shared ? "admin/engine/vector-job" : "workspace/vector-job";
  const snapshot = ref<Snapshot>(),
    error = ref(""),
    sending = ref(false),
    retry = ref(0);
  const busy = computed(
    () => sending.value || snapshot.value?.job?.status === "running",
  );
  let generation = 0;
  watch(
    [
      () => (shared && !user.value?.is_admin ? undefined : user.value?.id),
      () => (shared ? "shared" : current.value?.id),
      retry,
    ],
    ([account, id], previous, cleanup) => {
      const version = ++generation;
      if (account !== previous[0] || id !== previous[1]) {
        snapshot.value = undefined;
        sending.value = false;
        error.value = "";
      }
      if (!account || !id) return;
      let timer: number;
      const controller = new AbortController();
      cleanup(() => {
        generation++;
        controller.abort();
        clearTimeout(timer);
      });
      async function poll() {
        try {
          const data = await api<Snapshot>(
            shared ? endpoint : endpoint + "?project_id=" + id,
            {
              signal: AbortSignal.any([
                controller.signal,
                AbortSignal.timeout(10000),
              ]),
            },
          );
          if (version !== generation) return;
          snapshot.value = data;
          error.value = "";
        } catch {
          if (version !== generation) return;
          error.value = "暂时无法读取任务状态，正在重试";
        }
        timer = window.setTimeout(
          poll,
          busy.value || snapshot.value?.sync_pending || error.value
            ? 2000
            : 10000,
        );
      }
      void poll();
    },
    { immediate: true, flush: "sync" },
  );
  async function submit(full: boolean, restart = false) {
    if (busy.value || !snapshot.value || error.value) return;
    const version = generation;
    sending.value = true;
    try {
      const job = await api<Job>(
        restart && shared ? "admin/engine/restart" : endpoint,
        {
          method: "POST",
          body: restart ? undefined : JSON.stringify({ full }),
          signal: AbortSignal.timeout(15000),
        },
      );
      if (version === generation) snapshot.value.job = job;
    } finally {
      if (version === generation) {
        sending.value = false;
        retry.value++;
      }
    }
  }
  return { snapshot, busy, error, submit, reload: () => retry.value++ };
}
