/** Shared authenticated JSON client with consistent error handling. */

export async function api<T>(url: string, init: RequestInit = {}): Promise<T> {
  const token = sessionStorage.getItem('token') || '';
  const response = await fetch(url, {
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init.headers,
    },
  });
  const body: unknown = await response.json().catch(() => ({ detail: response.statusText }));
  if (!response.ok) {
    const detail = typeof body === 'object' && body !== null && 'detail' in body
      ? body.detail
      : undefined;
    throw new Error(typeof detail === 'string' ? detail : '请求失败');
  }
  return body as T;
}
