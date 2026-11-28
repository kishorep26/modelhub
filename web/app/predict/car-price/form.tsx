"use client";

import { useState } from "react";
import { Bar, Card } from "@/components/ui";
import { label, usd } from "@/lib/format";
import { postPrediction } from "@/lib/client";
import type { CarFeatureSpec, CarPrediction, PredictResponse } from "@/lib/types";

// Discrete numeric fields rendered as selects (must match the API's Literal types).
const DISCRETE: Record<string, number[]> = {
  num_of_doors: [2, 4],
  num_of_cylinders: [2, 3, 4, 5, 6, 8, 12],
  symboling: [-3, -2, -1, 0, 1, 2, 3],
};
const INTEGER = new Set(["curb_weight", "engine_size", "city_mpg", "highway_mpg", "peak_rpm", "horsepower"]);

function initial(spec: CarFeatureSpec): Record<string, string> {
  const v: Record<string, string> = {};
  for (const [k, s] of Object.entries(spec.categorical)) v[k] = s.mode;
  for (const [k, s] of Object.entries(spec.numeric)) {
    v[k] = String(INTEGER.has(k) || k in DISCRETE ? Math.round(s.median) : s.median);
  }
  return v;
}

export function CarForm({ spec }: { spec: CarFeatureSpec }) {
  const [values, setValues] = useState(() => initial(spec));
  const [result, setResult] = useState<PredictResponse<CarPrediction> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setPending(true);
    setError(null);
    const payload: Record<string, string | number> = {};
    for (const [k, v] of Object.entries(values)) {
      if (v === "") continue;
      payload[k] = k in spec.numeric ? Number(v) : v;
    }
    try {
      setResult(await postPrediction<CarPrediction>("car-price", payload));
    } catch (err) {
      setResult(null);
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setPending(false);
    }
  }

  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setValues((v) => ({ ...v, [k]: e.target.value }));
  const field = "mt-0.5 w-full rounded border border-zinc-300 bg-transparent px-2 py-1 text-sm text-zinc-900 dark:border-zinc-700 dark:text-zinc-100";

  const pred = result?.prediction;
  const contributions = pred?.contributions ?? [];
  const maxC = Math.max(1, ...contributions.map((c) => Math.abs(c.contribution)));

  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_24rem]">
      <Card>
        <form onSubmit={submit} className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {Object.entries(spec.categorical).map(([k, s]) => (
            <label key={k} className="text-xs text-zinc-500">
              {label(k)}
              <select value={values[k]} onChange={set(k)} className={field}>
                {s.choices.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
          ))}
          {Object.entries(spec.numeric).map(([k, s]) => (
            <label key={k} className="text-xs text-zinc-500">
              {label(k)}
              {DISCRETE[k] ? (
                <select value={values[k]} onChange={set(k)} className={field}>
                  {DISCRETE[k].map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type="number"
                  value={values[k]}
                  onChange={set(k)}
                  step={INTEGER.has(k) ? 1 : "any"}
                  className={field}
                  title={`training range ${s.min} to ${s.max}`}
                />
              )}
            </label>
          ))}
          <div className="col-span-full flex items-center gap-3">
            <button
              type="submit"
              disabled={pending}
              className="rounded bg-sky-700 px-4 py-2 text-sm font-medium text-white hover:bg-sky-800 disabled:opacity-60"
            >
              {pending ? "Predicting..." : "Estimate price"}
            </button>
            <button
              type="button"
              onClick={() => setValues(initial(spec))}
              className="text-sm text-zinc-500 hover:underline"
            >
              Reset to medians
            </button>
          </div>
        </form>
      </Card>

      <Card>
        {error ? <p className="text-sm text-rose-600">{error}</p> : null}
        {pred && result ? (
          <>
            <p className="text-xs text-zinc-500">Estimated 1985 list price</p>
            <p className="text-3xl font-semibold">{usd(pred.predicted_price)}</p>
            <p className="mt-1 text-xs text-zinc-500">
              model v{result.version} · request <span className="font-mono">{result.request_id.slice(0, 8)}</span>
            </p>
            <h3 className="mt-4 text-sm font-medium">Why this price?</h3>
            <p className="mb-2 text-xs text-zinc-500">
              Average training price {usd(pred.base_value ?? 0)}, plus per-feature contributions (tree-path
              decomposition; before rounding to cents they sum exactly to the estimate).
            </p>
            <ul className="space-y-1.5 text-xs">
              {contributions.slice(0, 10).map((c) => (
                <li key={c.feature} className="grid grid-cols-[8rem_1fr_4.5rem] items-center gap-2">
                  <span className="truncate">{label(c.feature)}</span>
                  <Bar value={c.contribution} max={maxC} signed />
                  <span className="text-right font-mono">
                    {c.contribution >= 0 ? "+" : "-"}
                    {usd(Math.abs(c.contribution))}
                  </span>
                </li>
              ))}
            </ul>
          </>
        ) : !error ? (
          <p className="text-sm text-zinc-500">Fill in the specs and press Estimate price.</p>
        ) : null}
      </Card>
    </div>
  );
}
