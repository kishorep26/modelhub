import "server-only";

const API_URL = process.env.MODELHUB_API_URL ?? "http://localhost:8000";
const API_KEY = process.env.MODELHUB_API_KEY ?? "";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown,
  ) {
    super(`ModelHub API responded ${status}`);
  }
}

/** Server-side fetch to the ModelHub API. The API key never reaches the browser. */
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "content-type": "application/json", "x-api-key": API_KEY, ...init?.headers },
    cache: "no-store",
    // Generous: a cold Vercel function may wake Neon and fetch model artifacts from Blob.
    signal: init?.signal ?? AbortSignal.timeout(20_000),
  });
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError(res.status, body);
  return body as T;
}

/** Like api(), but returns null instead of throwing, for pages that degrade gracefully. */
export async function tryApi<T>(path: string): Promise<T | null> {
  try {
    return await api<T>(path);
  } catch {
    return null;
  }
}
