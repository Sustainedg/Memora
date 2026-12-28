import { computed, ref, shallowRef } from "vue";
import type { Project, Graph, DashboardSummary } from "./api/contracts";
import { api, projectsUrl } from "./api/client";
import { router, destination, type Page } from "./navigation";
export const page = computed(() => router.currentRoute.value.name),
  sessionError = ref(""),
  user = ref<{
    id: string;
    email: string;
    is_admin: boolean;
    shared_engine?: boolean;
  }>(),
  projects = ref<Project[]>([]),
  availableProjects = computed(() =>
    projects.value.filter((p) => p.available !== false),
  ),
  current = ref<Project>(),
  graph = shallowRef<Graph>(),
  summary = ref<DashboardSummary>(),
  problem = ref(""),
  notice = ref(""),
  dirty = ref(false),
  note = computed(() =>
    page.value === "notes" &&
    router.currentRoute.value.hash.startsWith("#file=")
      ? router.currentRoute.value.hash.slice(6)
      : undefined,
  ),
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
export async function identify() {
  const token = sessionStorage.getItem("token");
  const account = await api<NonNullable<typeof user.value>>("me", {
    cache: "no-store",
  });
  if (token && token === sessionStorage.getItem("token")) user.value = account;
}
export function go(to: Page, path?: string) {
  return router.push(destination(to, current.value?.id, path));
}
export function choose(id: string, path?: string) {
  return router.push(destination("notes", id, path));
}
export function logout() {
  if (!canLeave()) return;
  clear();
  void router.replace("/login");
}
export function stopLoading() {
  job?.abort();
  busy.value = false;
}
export function clear() {
  job?.abort();
  notice.value = "";
  user.value = undefined;
  current.value = undefined;
  summary.value = undefined;
  graph.value = undefined;
  projects.value = [];
  sessionError.value = "";
  dirty.value = false;
  problem.value = "";
  busy.value = false;

  sessionStorage.removeItem("token");
  sessionStorage.removeItem("projectId");
  sessionStorage.removeItem("readingPosition");
}
export async function refresh(preferred?: string, forSearch = false) {
  preferred ??= router.currentRoute.value.params.projectId as
    string | undefined;
  if (preferred !== undefined && preferred !== current.value?.id) {
    current.value = undefined;
    graph.value = undefined;
    summary.value = undefined;
  }
  job?.abort();
  const { signal } = (job = new AbortController());
  busy.value = true;
  problem.value = "";
  try {
    const list = await api<Project[]>(projectsUrl, { signal });
    if (signal.aborted) return;
    const id =
      preferred ?? current.value?.id ?? sessionStorage.getItem("projectId");
    projects.value = list;
    const available = availableProjects.value;
    const target =
      available.find((p) => p.id === id) ||
      (preferred === undefined
        ? available.find((p) => p.is_default) || available[0]
        : undefined);
    if (!target) {
      if (dirty.value && current.value?.id === id)
        throw Error("项目不可用，当前草稿仍在编辑器中，请先复制保存。");
      current.value = undefined;
      graph.value = undefined;
      summary.value = undefined;
      if (
        list.some(
          (p) => p.available === false && (!preferred || p.id === preferred),
        )
      )
        throw Error(
          "项目不可用，请切换到其他项目，或在项目管理中检查同步目录。",
        );
      throw Error("项目不可用，请重新选择项目");
    }
    if (current.value?.id !== target.id) {
      graph.value = undefined;
      summary.value = undefined;
    }
    current.value = target;
    sessionStorage.setItem("projectId", target.id);
    if (preferred === undefined && !forSearch && page.value !== "sync") {
      graph.value = undefined;
      return true;
    }
    const results = await Promise.allSettled([
      api<Graph>(projectsUrl + "/" + target.id + "/graph", { signal }).then(
        (g) => {
          if (!signal.aborted) graph.value = g;
        },
      ),
      page.value === "sync"
        ? api<DashboardSummary>("dashboard?project_id=" + target.id, {
            signal,
          }).then((d) => {
            if (!signal.aborted) summary.value = d;
          })
        : undefined,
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
