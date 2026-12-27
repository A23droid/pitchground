import { API_URL, clearToken, getToken, RequestError, setToken } from "@/lib/api";

export { getToken, setToken, clearToken };

const AUTH_KEY = "pitchground_auth_v1";

export interface AuthSession {
  name: string;
  email: string;
  learnerId?: string;
}

export function saveAuth(session: AuthSession) {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(AUTH_KEY, JSON.stringify(session));
}

export function getAuth(): AuthSession | null {
  if (typeof window === "undefined") return null;
  const raw = window.localStorage.getItem(AUTH_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as AuthSession;
  } catch {
    return null;
  }
}

export function saveToken(token: string) {
  setToken(token);
}

export function clearAuth() {
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(AUTH_KEY);
  clearToken();
}

export function nameFromEmail(email: string): string {
  const local = email.split("@")[0] || "there";
  return local
    .replace(/[._-]+/g, " ")
    .split(" ")
    .filter(Boolean)
    .map((w) => w[0].toUpperCase() + w.slice(1))
    .join(" ");
}

export function googleAuthUrl(next = "/dashboard"): string {
  const params = new URLSearchParams({ next });
  return `${API_URL}/auth/google?${params.toString()}`;
}

export async function loginWithDemo(): Promise<AuthSession> {
  const active = activeGuestToken();
  if (active) {
    // Opening /login directly must not replace an active guest's history.
    try {
      return await completeTokenLogin(active);
    } catch (error) {
      if (!(error instanceof RequestError) || ![401, 403].includes(error.status)) throw error;
      clearAuth();
    }
  }
  const res = await fetch("/auth/demo", { method: "POST", headers: { "X-Pitchground-Guest": "resume" } });
  if (!res.ok) throw new Error("Demo login failed");
  const data = (await res.json()) as { token: string; name: string; email: string; learner_id: string };
  setToken(data.token);
  const session = { name: data.name, email: data.email, learnerId: data.learner_id };
  saveAuth(session);
  return session;
}

export async function completeTokenLogin(token: string): Promise<AuthSession> {
  const res = await fetch(`${API_URL}/auth/me`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new RequestError("Invalid session", res.status);
  const data = (await res.json()) as { name: string; email: string; learner_id: string };
  setToken(token);
  const session = { name: data.name, email: data.email, learnerId: data.learner_id };
  saveAuth(session);
  return session;
}

export function hasBackendSession(): boolean {
  return Boolean(getToken());
}

export function activeGuestToken(): string | null {
  return /^guest-[0-9a-f]{32}@practice\.invalid$/.test(getAuth()?.email ?? "") ? getToken() : null;
}

export async function rememberGuest(token: string) {
  const res = await fetch("/auth/demo/remember", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(15000),
  });
  if (!res.ok || !(await res.json()).remembered) throw new Error("Could not remember guest practice.");
}
