import { connection } from "next/server";
import { ApiUnavailable, Badge, Card, PageTitle } from "@/components/ui";
import { tryApi } from "@/lib/api";
import { label, num } from "@/lib/format";
import { pageMetadata } from "@/lib/site";
import type { DriftReport, MonitoringSummary } from "@/lib/types";

export const metadata = pageMetadata(
  "Monitoring",
  "Requests, errors, latency and data drift for both models over the last 24 hours, read from the prediction log.",
  "/monitoring",
);

/** With fewer requests than this, p50 and p95 say nothing about the service. */
const MIN_FOR_PERCENTILES = 20;

const MODELS = ["car-price", "school-recommender"];

/** Tiny dependency-free histogram of recent scalar outputs. */
function Histogram({ values, bins = 12 }: { values: number[]; bins?: number }) {
  if (values.length === 0) return <p className="text-sm text-zinc-500">No predictions in this window.</p>;
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const width = hi > lo ? (hi - lo) / bins : 1;
  const counts = Array.from({ length: bins }, () => 0);
  for (const v of values) counts[Math.min(bins - 1, Math.floor((v - lo) / width))]! += 1;
  const max = Math.max(...counts);
  return (
    <div>
      <div className="flex h-24 items-end gap-0.5" role="img" aria-label={`histogram of ${values.length} recent outputs`}>
        {counts.map((c, i) => (
          <div
            key={i}
            className="flex-1 rounded-t bg-sky-600"
            style={{ height: `${max ? (c / max) * 100 : 0}%` }}
            title={`${num(lo + i * width)} to ${num(lo + (i + 1) * width)}: ${c}`}
          />
        ))}
      </div>
      <div className="mt-1 flex justify-between font-mono text-xs text-zinc-500">
        <span>{num(lo)}</span>
        <span>{num(hi)}</span>
      </div>
    </div>
  );
}

export default async function MonitoringPage() {
  await connection();
  const [summary, ...drift] = await Promise.all([
    tryApi<MonitoringSummary>("/monitoring/summary?hours=24"),
    ...MODELS.map((m) => tryApi<DriftReport>(`/models/${m}/drift`)),
  ]);
  if (!summary) return <ApiUnavailable />;

  return (
    <>
      <PageTitle
        title="Monitoring"
        subtitle="Last 24 hours, from the prediction log in Postgres."
      />
      <div className="grid gap-4 md:grid-cols-2">
        {MODELS.map((name, idx) => {
          const m = summary.models[name];
          const d = drift[idx] as DriftReport | null;
          return (
            <Card key={name}>
              <h2 className="font-medium">{name}</h2>
              {m ? (
                <>
                  <dl className="mt-3 grid grid-cols-4 gap-2 text-sm">
                    <div>
                      <dt className="text-xs text-zinc-500">Requests</dt>
                      <dd className="font-mono">{m.requests}</dd>
                    </div>
                    <div>
                      <dt className="text-xs text-zinc-500">Error rate</dt>
                      <dd className="font-mono">{(m.error_rate * 100).toFixed(1)}%</dd>
                    </div>
                    {m.requests >= MIN_FOR_PERCENTILES ? (
                      <>
                        <div>
                          <dt className="text-xs text-zinc-500">p50</dt>
                          <dd className="font-mono">{m.p50_latency_ms ?? "-"} ms</dd>
                        </div>
                        <div>
                          <dt className="text-xs text-zinc-500">p95</dt>
                          <dd className="font-mono">{m.p95_latency_ms ?? "-"} ms</dd>
                        </div>
                      </>
                    ) : (
                      <div className="col-span-2">
                        <dt className="text-xs text-zinc-500">p50 and p95</dt>
                        <dd className="text-zinc-500">
                          shown from {MIN_FOR_PERCENTILES} requests
                        </dd>
                      </div>
                    )}
                  </dl>
                  <p className="mt-2 text-xs text-zinc-500">
                    By version:{" "}
                    {Object.entries(m.versions)
                      .map(([v, s]) => `v${v}: ${s.requests} req, avg ${s.avg_latency_ms} ms`)
                      .join(" · ")}
                  </p>
                  <h3 className="mt-4 mb-1 text-sm font-medium">
                    {name === "car-price" ? "Predicted prices (USD)" : "Distance to top match"}
                  </h3>
                  <Histogram values={m.recent_outputs} />
                </>
              ) : (
                <p className="mt-2 text-sm text-zinc-500">No traffic in this window.</p>
              )}
              <h3 className="mt-4 mb-1 text-sm font-medium">Data drift (PSI / flag threshold vs training data)</h3>
              {d ? (
                <>
                  <p className="text-xs text-zinc-500">
                    {d.n_samples} logged inputs, {d.window_start.slice(0, 16).replace("T", " ")} to{" "}
                    {d.window_end.slice(0, 16).replace("T", " ")} UTC
                  </p>
                  {Object.keys(d.features).length === 0 ? (
                    <p className="text-sm text-zinc-500">Not enough samples for a PSI estimate (needs 30).</p>
                  ) : (
                    <ul className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                      {Object.entries(d.features)
                        .sort((a, b) => b[1].psi - a[1].psi)
                        .slice(0, 10)
                        .map(([f, s]) => (
                          <li key={f} className="flex items-center justify-between gap-2">
                            <span className="truncate">{f === "__prediction__" ? "model output" : label(f)}</span>
                            <span title={`flag above ${s.threshold.toFixed(2)} (small-sample aware)`}>
                              <Badge tone={s.status === "drift" ? "red" : s.status === "warn" ? "amber" : "green"}>
                                {s.psi.toFixed(2)} / {s.threshold.toFixed(2)}
                              </Badge>
                            </span>
                          </li>
                        ))}
                    </ul>
                  )}
                </>
              ) : (
                <p className="text-sm text-zinc-500">No drift report yet.</p>
              )}
            </Card>
          );
        })}
      </div>
    </>
  );
}
