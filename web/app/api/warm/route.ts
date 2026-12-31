import { api } from "@/lib/api";

// One instance forwards at most one warm-up per interval: once the API is warm, repeating
// the call does nothing useful, and this keeps a script hammering the route off the API.
let lastForwarded = 0;
const EVERY_MS = 30_000;

/**
 * Browser -> Next.js -> ModelHub API `POST /warm`: load the production models now, so the
 * visitor's first prediction doesn't wait for a cold start. Sent by <WarmApi />.
 * Returns no data: 204 when the API is (being) warmed, 503 when it could not be reached.
 */
export async function POST(): Promise<Response> {
  const now = Date.now();
  if (now - lastForwarded < EVERY_MS) return new Response(null, { status: 204 });
  lastForwarded = now;
  try {
    await api("/warm", { method: "POST" });
    return new Response(null, { status: 204 });
  } catch {
    lastForwarded = 0; // let the next visitor try again straight away
    return new Response(null, { status: 503 });
  }
}
