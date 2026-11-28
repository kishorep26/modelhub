import { NextResponse, type NextRequest } from "next/server";
import { ApiError, api } from "@/lib/api";

// Only these models can be called through the public web proxy.
const ALLOWED = new Set(["car-price", "school-recommender"]);

/** The visitor's IP as seen by Vercel's edge (x-real-ip is set by the platform; locally it
 * falls back to x-forwarded-for, then a constant). The API only trusts this header from
 * the proxy key, and stores it only as a keyed hash, for per-visitor rate limits. */
function clientIp(req: NextRequest): string {
  const real = req.headers.get("x-real-ip")?.trim();
  if (real) return real;
  const forwarded = req.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  return forwarded || "local";
}

/**
 * Browser -> Next.js -> ModelHub API. Keeps the API key server-side and pins the alias to
 * `production`, so the public site can't be used to probe arbitrary versions.
 */
export async function POST(req: NextRequest, ctx: RouteContext<"/api/predict/[model]">) {
  const { model } = await ctx.params;
  if (!ALLOWED.has(model)) return NextResponse.json({ detail: "unknown model" }, { status: 404 });
  const body: unknown = await req.json().catch(() => null);
  if (body === null || typeof body !== "object" || Array.isArray(body)) {
    return NextResponse.json({ detail: "expected a JSON object" }, { status: 400 });
  }
  try {
    const data = await api(`/models/${model}/versions/production/predict?explain=true`, {
      method: "POST",
      body: JSON.stringify(body),
      headers: { "x-modelhub-client-ip": clientIp(req) },
    });
    return NextResponse.json(data);
  } catch (e) {
    if (e instanceof ApiError) return NextResponse.json(e.detail, { status: e.status });
    return NextResponse.json({ detail: "ModelHub API unreachable" }, { status: 502 });
  }
}
