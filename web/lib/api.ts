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

/**
 * How long a prerendered page serves registry data before it is refreshed in the
 * background. The registry only changes when a model is registered or an alias moves.
 * Keep the pages' `export const revalidate` (which must be a literal) equal to this.
 */
export const REGISTRY_TTL_SECONDS = 300;

type ApiInit = RequestInit & {
  /** Cache the response for this many seconds. Omit for a live, uncached call. */
  revalidate?: number;
};

/** Server-side fetch to the ModelHub API. The API key never reaches the browser. */
export async function api<T>(path: string, init?: ApiInit): Promise<T> {
  const { revalidate, ...rest } = init ?? {};
  const res = await fetch(`${API_URL}${path}`, {
    ...rest,
    headers: { "content-type": "application/json", "x-api-key": API_KEY, ...rest.headers },
    ...(revalidate === undefined ? { cache: "no-store" as const } : { next: { revalidate } }),
    // Generous: a cold Vercel function may wake Neon and fetch model artifacts from Blob.
    signal: rest.signal ?? AbortSignal.timeout(20_000),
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

/**
 * Registry read for a prerendered page (catalog, model details, prediction forms).
 *
 * These pages are served from the CDN and refreshed in the background, so a visitor never
 * waits for a cold API or a sleeping database. If the API fails while a page is being
 * refreshed, this throws and Next.js keeps serving the last good page; it does not cache
 * an "API unavailable" page for five minutes. A 404 is thrown too, for `notFound()`.
 *
 * It returns null only during `next build` when there is no API to ask (CI, a local
 * build): the page is built with a placeholder and fills in on its first refresh.
 */
export async function registryRead<T>(path: string): Promise<T | null> {
  try {
    return await api<T>(path, { revalidate: REGISTRY_TTL_SECONDS });
  } catch (e) {
    const missing = e instanceof ApiError && e.status === 404;
    if (!missing && process.env.NEXT_PHASE === "phase-production-build") return null;
    throw e;
  }
}
