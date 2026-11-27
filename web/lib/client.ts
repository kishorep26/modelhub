import type { PredictResponse } from "./types";

interface ValidationDetail {
  loc: (string | number)[];
  msg: string;
}

/** Browser-side call to the Next.js proxy (/api/predict/[model]); never sees the API key. */
export async function postPrediction<T>(model: string, payload: unknown): Promise<PredictResponse<T>> {
  const res = await fetch(`/api/predict/${model}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    const message = Array.isArray(detail)
      ? (detail as ValidationDetail[]).map((d) => `${d.loc.join(".")}: ${d.msg}`).join("; ")
      : typeof detail === "string"
        ? detail
        : res.statusText;
    throw new Error(res.status === 429 ? `Rate limited: ${message}` : message);
  }
  return body as PredictResponse<T>;
}
