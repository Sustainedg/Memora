export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
export async function api<T>(url: string, init: RequestInit = {}): Promise<T> {
  const token = sessionStorage.getItem("token");
  const response = await fetch("/api/" + url, {
    cache: "no-store",
    ...init,
    headers: {
      ...(token ? { Authorization: "Bearer " + token } : {}),
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    if (
      response.status === 401 &&
      token &&
      token === sessionStorage.getItem("token")
    )
      window.dispatchEvent(new Event("session-expired"));
    const detail = body?.detail;
    const message = Array.isArray(detail)
      ? detail.map((item) => item.msg).join(" · ")
      : typeof detail === "string"
        ? detail
        : "服务暂时不可用，请重试";
    throw new ApiError(response.status, message);
  }
  return body as T;
}
export function send<T>(
  url: string,
  method: string,
  data?: unknown,
  headers?: Record<string, string>,
) {
  return api<T>(url, {
    method,
    body: data === undefined ? undefined : JSON.stringify(data),
    headers,
  });
}
export const projectsUrl = "workspace/projects";
export const storageUrl = "workspace/storage";
export const engineStatusUrl = "admin/engine/status";
export const engineCompatibilityUrl = "admin/engine/compatibility";
export const installationJobUrl = "installation/job";
export const installationCancelUrl = "installation/cancel";
export const installationCatalogUrl = "installation";
export const installationLocalUrl = "installation/local";
export function installationSubmitUrl(
  action: "install" | "upgrade",
  version?: string,
  idempotencyKey?: string,
) {
  const query: string[] = [];
  if (version) query.push("version=" + encodeURIComponent(version));
  if (idempotencyKey)
    query.push("idempotency_key=" + encodeURIComponent(idempotencyKey));
  return "installation/" + action + (query.length ? "?" + query.join("&") : "");
}
export const noteUrl = (id: string, path: string) =>
  projectsUrl +
  "/" +
  id +
  "/notes/" +
  path.split("/").map(encodeURIComponent).join("/");
export function size(n: number) {
  return n < 1024
    ? n + " B"
    : n < 1048576
      ? (n / 1024).toFixed(1) + " KB"
      : (n / 1048576).toFixed(1) + " MB";
}
