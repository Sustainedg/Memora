import { ref, shallowRef } from "vue";
import type { Project, Graph, DashboardSummary } from "./api/contracts";
import { api, projectsUrl } from "./api/client";
export type Page =
  "overview" | "notes" | "graph" | "projects" | "settings" | "versions";
export const page = ref<Page>("overview"),
  user = ref<{ id: string; email: string; is_admin: boolean }>(),
  projects = ref<Project[]>([]),
  current = ref<Project>(),
  graph = shallowRef<Graph>(),
  summary = ref<DashboardSummary>(),
  problem = ref(""),
  notice = ref(""),
  dirty = ref(false),
  note = ref<string>(),
  busy = ref(false);
let timer: number, job: AbortController | undefined;
export function toast(value: unknown) {
  notice.value = value instanceof Error ? value.message : String(value);
  clearTimeout(timer);
  timer = window.setTimeout(() => (notice.value = ""), 4500);
}
export function canLeave() {
  return !dirty.value || confirm("有未保存的修改，确定放弃？");
}
export function go(to: Page, path?: string) {
  if (page.value === to && note.value === path) return;
  if (!canLeave()) return;
  dirty.value = false;
  note.value = path;
  page.value = to;
}
export function clear() {
  job?.abort();
  notice.value = "";
  user.value = undefined;
  current.value = undefined;
  summary.value = undefined;
  graph.value = undefined;
  projects.value = [];
  note.value = undefined;
  page.value = "overview";
  dirty.value = false;
  problem.value = "";
  busy.value = false;
  sessionStorage.removeItem("versionsFor");
  sessionStorage.removeItem("token");
  sessionStorage.removeItem("projectId");
}
export async function refresh(preferred?: string) {
  job?.abort();
  const { signal } = (job = new AbortController());
  busy.value = true;
  problem.value = "";
  try {
    const list = await api<Project[]>(projectsUrl, { signal });
    if (signal.aborted) return;
    const id =
      preferred || current.value?.id || sessionStorage.getItem("projectId");
    const target =
      list.find((p) => p.id === id) ||
      (!preferred ? list.find((p) => p.is_default) || list[0] : undefined);
    if (!target) throw Error("没有可用项目，请检查项目同步状态");
    if (current.value?.id !== target.id) {
      graph.value = undefined;
      summary.value = undefined;
      note.value = undefined;
    }
    projects.value = list;
    current.value = target;
    sessionStorage.setItem("projectId", target.id);
    const results = await Promise.allSettled([
      api<Graph>(projectsUrl + "/" + target.id + "/graph", { signal }).then(
        (g) => {
          if (!signal.aborted) graph.value = g;
        },
      ),
      api<DashboardSummary>("dashboard?project_id=" + target.id, {
        signal,
      }).then((d) => {
        if (!signal.aborted) summary.value = d;
      }),
    ]);
    for (const r of results) if (r.status === "rejected") throw r.reason;
    return !signal.aborted;
  } catch (e) {
    if (!signal.aborted)
      problem.value = e instanceof Error ? e.message : "加载失败";
  } finally {
    if (!signal.aborted) busy.value = false;
  }
}
export async function choose(id: string, path?: string) {
  if (!canLeave()) return;
  dirty.value = false;
  page.value = "overview";
  note.value = undefined;
  if (id !== current.value?.id) {
    current.value = undefined;
    graph.value = undefined;
    summary.value = undefined;
  }
  if ((await refresh(id)) && path && current.value?.id === id)
    go("notes", path);
}
