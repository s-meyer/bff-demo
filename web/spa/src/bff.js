// Everything the SPA needs to know about authentication. No tokens, no auth library:
// the browser sends the HttpOnly session cookie automatically (same origin).

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function fetchMe() {
  const res = await fetch('/bff/me');
  if (!res.ok) throw new ApiError(res.status, `Error ${res.status}`);
  const data = await res.json();
  return data.authenticated ? data.user : null;
}

export function login() {
  const returnUrl = window.location.pathname + window.location.search;
  window.location.href = `/bff/login?returnUrl=${encodeURIComponent(returnUrl)}`;
}

export async function logout() {
  const res = await fetch('/bff/logout', { method: 'POST', headers: { 'X-CSRF': '1' } });
  if (!res.ok) throw new ApiError(res.status, `Sign-out failed (${res.status})`);
  const { logoutUrl } = await res.json();
  window.location.href = logoutUrl;
}

export async function api(path, options = {}) {
  const res = await fetch(`/api${path}`, {
    ...options,
    headers: {
      'X-CSRF': '1',
      'Content-Type': 'application/json',
      ...(options.headers ?? {}),
    },
  });
  if (res.status === 401) throw new ApiError(401, 'Not signed in (anymore)');
  if (!res.ok) throw new ApiError(res.status, `API error ${res.status}`);
  return res.json();
}
