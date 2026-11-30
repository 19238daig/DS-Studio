export async function engineeringAPI<T>(path: string, body?: unknown): Promise<T> {
  const base = import.meta.env.VITE_API_BASE || '/api/v1';
  const response = await fetch(base + path, body === undefined ? { credentials: 'include' } : {
    credentials: 'include', method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) window.dispatchEvent(new Event('ds-auth-required'));
    throw new Error(data.message || '操作失败，请重试');
  }
  return data;
}
