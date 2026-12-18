import { ref } from "vue";
import { api, send, projectsUrl } from "./api/client";

export type Access = "none" | "read" | "write" | "delete";
type Member = { id: string; name: string; status: string; access: Access };
type Membership = { version: number; members: Member[] };

export function membership(projectId: string) {
  const url = projectsUrl + "/" + projectId + "/members";
  const data = ref<Membership>(),
    busy = ref(false),
    error = ref(""),
    message = ref("");
  let alive = true;
  function dispose() {
    alive = false;
    data.value = undefined;
  }
  async function refresh(change?: { id: string; access: Access }) {
    if (!alive || busy.value) return;
    busy.value = true;
    error.value = "";
    message.value = "";
    try {
      if (change && data.value) {
        await send(url + "/" + change.id, "PUT", {
          version: data.value.version,
          access: change.access,
        });
        if (!alive) return;
        message.value = "权限已更新";
      }
      const result = await api<Membership>(url, { cache: "no-store" });
      if (alive) data.value = result;
    } catch (e) {
      if (alive) {
        data.value = undefined;
        error.value = (e as Error).message;
      }
    } finally {
      busy.value = false;
    }
  }
  return { data, busy, error, message, refresh, dispose };
}
