import { NextResponse, type NextRequest } from "next/server";
import { ApiError, api } from "@/lib/api";

// Only these models can be called through the public web proxy.
const ALLOWED = new Set(["car-price", "school-recommender"]);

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
    });
    return NextResponse.json(data);
  } catch (e) {
    if (e instanceof ApiError) return NextResponse.json(e.detail, { status: e.status });
    return NextResponse.json({ detail: "ModelHub API unreachable" }, { status: 502 });
  }
}
