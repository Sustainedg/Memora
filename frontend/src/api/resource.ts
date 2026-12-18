import { onScopeDispose, shallowRef, ref } from "vue";
import { api } from "./client";

export function useResource<T>(url: string) {
  const data = shallowRef<T>(),
    loading = ref(false),
    error = ref("");
  let request: AbortController | undefined;
  onScopeDispose(() => request?.abort());
  async function load() {
    request?.abort();
    const { signal } = (request = new AbortController());
    loading.value = true;
    error.value = "";
    data.value = undefined;
    try {
      const result = await api<T>(url, { signal, cache: "no-store" });
      if (!signal.aborted) data.value = result;
    } catch (e) {
      if (!signal.aborted) error.value = (e as Error).message;
    } finally {
      if (!signal.aborted) loading.value = false;
    }
  }
  void load();
  return { data, error, loading, load };
}
