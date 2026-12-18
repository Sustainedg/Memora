import { ref } from "vue";
import { api, projectsUrl, ApiError } from "./api/client";
export type Mode = "indexed" | "vector" | "hybrid";
type Hit = {
  project_id: string;
  path: string;
  preview: string;
  sha256: string;
};
export function createSearch() {
  const busy = ref(false),
    error = ref(""),
    hits = ref<Hit[]>();
  let active: AbortController | undefined;
  function reset() {
    active?.abort();
    active = undefined;
    busy.value = false;
    error.value = "";
    hits.value = undefined;
  }
  async function run(q: string, project_ids: string[], mode: Mode) {
    if (
      busy.value ||
      !q.trim() ||
      !project_ids.length ||
      project_ids.length > 32
    )
      return;
    reset();
    busy.value = true;
    const task = new AbortController();
    active = task;
    const timer = setTimeout(() => task.abort(), 60000);
    try {
      const rows = await api<Hit[]>(projectsUrl + "/search", {
        method: "POST",
        body: JSON.stringify({ q: q.trim(), project_ids, mode }),
        signal: task.signal,
        cache: "no-store",
      });
      if (active === task) hits.value = rows;
    } catch (e) {
      if (active === task)
        error.value = task.signal.aborted
          ? "搜索超时，请重试"
          : e instanceof ApiError
            ? e.message
            : "连接失败，请检查网络后重试";
    } finally {
      clearTimeout(timer);
      if (active === task) {
        busy.value = false;
        active = undefined;
      }
    }
  }
  return { busy, error, hits, reset, run };
}

export function searchPreview(raw: string) {
  const text = raw.replace(/\r\n/g, "\n");
  if (!text.startsWith("---\n")) return text;
  const end = text.indexOf("\n---\n", 3);
  if (end < 0) return "打开笔记查看正文";
  return (
    text
      .slice(end + 5)
      .replace(/^\s*#{1,6}\s+/, "")
      .trim() || "打开笔记查看正文"
  );
}
