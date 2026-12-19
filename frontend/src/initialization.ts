import { computed, ref, onScopeDispose } from "vue";
import { api, ApiError } from "./api/client";

export type WizardData = {
  email: string;
  password: string;
  postgres: null | {
    host: string;
    port: number;
    database: string;
    username: string;
    password: string;
  };
  model: "zh" | "en" | "openai" | "custom";
  api_key?: string;
  api_base?: string;
  embedding_model?: string;
  dimensions?: number;
  rerank: boolean;
};
type Status = {
  status:
    | "new"
    | "running"
    | "starting"
    | "ready"
    | "occupied"
    | "interrupted"
    | "database"
    | "storage"
    | "failed";
  requires_code?: boolean;
  id?: string;
};
const errors = {
  occupied:
    "平台库或共享引擎库已有数据。请使用空平台库，并确认 basic_memory_shared 尚不存在。",
  interrupted: "上次初始化被中断。请重新填写并提交。",
  database: "无法初始化数据库，请检查连接信息、建库权限和服务器存储。",
  storage: "无法写入本地数据，请检查存储空间和目录权限。",
  failed: "初始化未完成，请检查服务端配置后重试。",
};

export function useInitialization(ready: () => void) {
  const state = ref<Status>();
  const error = ref("");
  const sending = ref(false);
  const busy = computed(
    () =>
      sending.value ||
      !state.value ||
      ["running", "starting", "ready"].includes(state.value.status),
  );
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  let generation = 0;
  let failures = 0;
  onScopeDispose(() => {
    generation++;
    controller.abort();
    clearTimeout(timer);
  });
  function signal() {
    return AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
  }
  async function poll() {
    const ticket = ++generation;
    clearTimeout(timer);
    try {
      const result = await api<Status>("bootstrap", { signal: signal() });
      if (ticket !== generation) return;
      state.value = result;
      failures = 0;
      error.value = "";
      if (result.status === "ready") {
        ready();
        return;
      }
      if (result.status !== "running" && result.status !== "starting") {
        if (result.status !== "new") error.value = errors[result.status];
        return;
      }
    } catch {
      if (ticket !== generation) return;
      if (++failures >= 3)
        error.value = "正在重新连接平台，连接恢复后将自动更新。";
    }
    timer = setTimeout(poll, failures ? 1800 : 800);
  }
  async function submit(data: WizardData, code: string) {
    if (busy.value) return;
    const ticket = ++generation;
    sending.value = true;
    error.value = "";
    try {
      const result = await api<{ id: string }>("bootstrap", {
        method: "POST",
        headers: { "X-Setup-Code": code },
        body: JSON.stringify(data),
        signal: signal(),
      });
      if (ticket !== generation) return;
      state.value = { ...state.value, status: "running", id: result.id };
    } catch (e) {
      if (ticket !== generation) return;
      if (e instanceof ApiError && e.status !== 409) {
        error.value = e.message;
        return;
      }
      state.value = { ...state.value, status: "running" };
    } finally {
      if (ticket === generation) sending.value = false;
    }
    if (ticket === generation) void poll();
  }
  void poll();
  return { state, busy, error, submit };
}
