import {
  createRouter,
  createMemoryHistory,
  createWebHistory,
} from "vue-router";
export const router = createRouter({
  history:
    typeof window === "undefined" ? createMemoryHistory() : createWebHistory(),
  routes: [
    { path: "/", redirect: "/app" },
    { path: "/login", name: "login", component: () => import("./Login.vue") },
    {
      path: "/app",
      component: () => import("./workspace/WorkspaceLayout.vue"),
      children: [
        {
          path: "",
          name: "home",
          component: () => import("./workspace/OpenVault.vue"),
        },
        {
          path: "projects/:projectId",
          redirect: (to) => ({ name: "notes", params: to.params }),
        },
        {
          path: "projects/:projectId/notes",
          name: "notes",
          component: () => import("./Notes.vue"),
        },
        {
          path: "projects/:projectId/graph",
          name: "graph",
          component: () => import("./Graph.vue"),
          props: { full: true },
        },
        {
          path: "settings",
          component: () => import("./workspace/SettingsCenter.vue"),
          meta: { settings: true },
          children: [
            {
              path: "",
              name: "profile",
              component: () => import("./workspace/Profile.vue"),
            },
            {
              path: "projects",
              alias: "/app/projects",
              name: "projects",
              component: () => import("./Projects.vue"),
            },
            {
              path: "agents",
              alias: "/app/agents",
              name: "agents",
              component: () => import("./Agents.vue"),
            },
            {
              path: "credentials",
              alias: "/app/credentials",
              name: "credentials",
              component: () => import("./Agents.vue"),
              props: { credentialsOnly: true },
            },
            {
              path: "preferences",
              name: "settings",
              component: () => import("./Settings.vue"),
            },
            {
              path: "sync",
              alias: "/app/sync",
              name: "sync",
              component: () => import("./workspace/Sync.vue"),
            },
            {
              path: "space",
              name: "space",
              component: () => import("./workspace/Home.vue"),
            },
          ],
        },
      ],
    },
    {
      path: "/admin",
      meta: { admin: true },
      component: () => import("./admin/AdminLayout.vue"),
      children: [
        {
          path: "",
          name: "admin",
          component: () => import("./admin/Platform.vue"),
        },
        {
          path: "engine/settings",
          name: "engineSettings",
          component: () => import("./Settings.vue"),
        },
        {
          path: "engine",
          name: "versions",
          component: () => import("./admin/Engine.vue"),
        },
        {
          path: "update",
          name: "updates",
          component: () => import("./admin/Update.vue"),
        },
      ],
    },
    {
      path: "/:pathMatch(.*)*",
      name: "missing",
      component: () => import("./Missing.vue"),
    },
  ],
  scrollBehavior: () => ({ top: 0 }),
});
export type Page =
  | "home"
  | "projects"
  | "profile"
  | "space"
  | "notes"
  | "graph"
  | "agents"
  | "credentials"
  | "settings"
  | "sync"
  | "admin"
  | "engineSettings"
  | "versions"
  | "updates";
export function destination(name: Page, id?: string, path?: string) {
  const scoped = ["notes", "graph"].includes(name);
  if (scoped && !id) throw Error("请选择项目");
  return {
    name,
    params: scoped ? { projectId: id } : {},
    hash: name === "notes" && path !== undefined ? "#file=" + path : "",
  };
}
