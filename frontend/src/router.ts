import { router } from "./navigation";
import {
  user,
  identify,
  sessionError,
  clear,
  canLeave,
  dirty,
  refresh,
  current,
  stopLoading,
} from "./state";
router.beforeEach(async (to) => {
  if (!user.value && sessionStorage.getItem("token")) {
    try {
      await identify();
    } catch (e) {
      clear();
      sessionError.value = (e as Error).message;
    }
  }
  if (!user.value) {
    if (to.meta.admin)
      return {
        name: "login",
        query: { area: to.name === "versions" ? "engine" : "platform" },
      };
    return to.name === "login" || "/login";
  }
  if (to.name === "login" || (to.meta.admin && !user.value.is_admin))
    return "/app";
  if (
    user.value.shared_engine &&
    (to.name === "settings" || to.name === "sync")
  )
    return { name: "profile" };
  if (!user.value.shared_engine && to.name === "engineSettings")
    return { name: "versions" };
  if (to.name === "notes" && to.hash) {
    const path = to.hash.slice(6);
    if (
      !to.hash.startsWith("#file=") ||
      (path &&
        (path.includes("\\") ||
          path
            .split("/")
            .some((part) => !part || part === "." || part === "..")))
    )
      return { name: "notes", params: to.params };
  }
  return canLeave();
});
router.afterEach((to, from, failure) => {
  if (failure) return;
  dirty.value = false;
  if (!user.value || !to.matched.some((record) => record.path === "/app")) {
    stopLoading();
    return;
  }
  const id = to.params.projectId as string | undefined;
  if (
    (to.name !== from.name && to.name === "sync") ||
    (id && !from.params.projectId) ||
    !current.value ||
    (id && id !== current.value.id) ||
    !from.matched.some((record) => record.path === "/app")
  )
    void refresh(id);
});
export { router };
