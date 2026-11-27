"use client";

import { useState } from "react";
import { Badge, Card } from "@/components/ui";
import { postPrediction } from "@/lib/client";
import { GRADE_LETTER, label, num } from "@/lib/format";
import type { PredictResponse, SchoolFeatureSpec, SchoolRecommendations } from "@/lib/types";

const field =
  "mt-0.5 w-full rounded border border-zinc-300 bg-transparent px-2 py-1 text-sm text-zinc-900 dark:border-zinc-700 dark:text-zinc-100";

export function SchoolForm({ spec }: { spec: SchoolFeatureSpec }) {
  const [school, setSchool] = useState(spec.schools[0] ?? "");
  const [k, setK] = useState(5);
  const [city, setCity] = useState("");
  const [minGrade, setMinGrade] = useState("");
  const [levels, setLevels] = useState<string[]>([]);
  const [result, setResult] = useState<PredictResponse<SchoolRecommendations> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setPending(true);
    setError(null);
    const filters: Record<string, unknown> = { levels };
    if (city) filters.city = city;
    if (minGrade) filters.min_grade = Number(minGrade);
    try {
      setResult(await postPrediction<SchoolRecommendations>("school-recommender", { school_name: school, k, filters }));
    } catch (err) {
      setResult(null);
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setPending(false);
    }
  }

  const toggle = (lvl: string) =>
    setLevels((cur) => (cur.includes(lvl) ? cur.filter((l) => l !== lvl) : [...cur, lvl]));

  const rec = result?.prediction;
  return (
    <div className="grid gap-4 lg:grid-cols-[22rem_1fr]">
      <Card>
        <form onSubmit={submit} className="space-y-3">
          <label className="block text-xs text-zinc-500">
            School you like
            <input
              list="school-names"
              value={school}
              onChange={(e) => setSchool(e.target.value)}
              className={field}
              required
            />
            <datalist id="school-names">
              {spec.schools.map((s) => (
                <option key={s} value={s} />
              ))}
            </datalist>
          </label>
          <label className="block text-xs text-zinc-500">
            City (optional filter)
            <select value={city} onChange={(e) => setCity(e.target.value)} className={field}>
              <option value="">Any city</option>
              {spec.cities.map((c) => (
                <option key={c}>{c}</option>
              ))}
            </select>
          </label>
          <label className="block text-xs text-zinc-500">
            Minimum state grade
            <select value={minGrade} onChange={(e) => setMinGrade(e.target.value)} className={field}>
              <option value="">Any</option>
              {[5, 4, 3, 2].map((g) => (
                <option key={g} value={g}>
                  {GRADE_LETTER[g]} or better
                </option>
              ))}
            </select>
          </label>
          <fieldset className="text-xs text-zinc-500">
            <legend>Must serve</legend>
            <div className="mt-1 flex flex-wrap gap-3 text-sm text-zinc-800 dark:text-zinc-200">
              {spec.levels.map((lvl) => (
                <label key={lvl} className="flex items-center gap-1">
                  <input type="checkbox" checked={levels.includes(lvl)} onChange={() => toggle(lvl)} />
                  {lvl}
                </label>
              ))}
            </div>
          </fieldset>
          <label className="block text-xs text-zinc-500">
            How many results ({k})
            <input type="range" min={1} max={10} value={k} onChange={(e) => setK(Number(e.target.value))} className="w-full" />
          </label>
          <button
            type="submit"
            disabled={pending}
            className="rounded bg-sky-700 px-4 py-2 text-sm font-medium text-white hover:bg-sky-800 disabled:opacity-60"
          >
            {pending ? "Searching..." : "Recommend schools"}
          </button>
        </form>
      </Card>

      <div className="space-y-3">
        {error ? (
          <Card>
            <p className="text-sm text-rose-600">{error}</p>
          </Card>
        ) : null}
        {rec && result ? (
          <>
            <p className="text-sm text-zinc-500">
              Schools most similar to <span className="font-medium text-zinc-800 dark:text-zinc-200">{rec.query_school}</span>{" "}
              ({rec.candidates_after_filters} candidates after filters, model v{result.version})
            </p>
            {rec.matches.length === 0 ? (
              <Card>
                <p className="text-sm">No school matches those filters. Try relaxing them.</p>
              </Card>
            ) : null}
            {rec.matches.map((m, i) => (
              <Card key={m.school_name}>
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h3 className="font-medium">
                    {i + 1}. {m.school_name}
                  </h3>
                  <span className="font-mono text-xs text-zinc-500">distance {num(m.distance)}</span>
                </div>
                <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
                  <Badge tone={m.school_grade >= 4 ? "green" : m.school_grade === 3 ? "amber" : "red"}>
                    Grade {GRADE_LETTER[m.school_grade] ?? m.school_grade}
                  </Badge>
                  <Badge>
                    {m.city} {m.zipcode}
                  </Badge>
                  <Badge>{m.total_students.toLocaleString("en-US")} students</Badge>
                  {m.levels.map((l) => (
                    <Badge key={l}>{l}</Badge>
                  ))}
                </div>
                {m.most_similar_on && m.most_similar_on.length > 0 ? (
                  <p className="mt-2 text-xs text-zinc-500">
                    Closest on:{" "}
                    {m.most_similar_on
                      .map((f) => `${label(f.feature)} (${num(f.query_value, 1)} vs ${num(f.match_value, 1)})`)
                      .join(", ")}
                  </p>
                ) : null}
              </Card>
            ))}
          </>
        ) : !error ? (
          <Card>
            <p className="text-sm text-zinc-500">Pick a school and press Recommend schools.</p>
          </Card>
        ) : null}
      </div>
    </div>
  );
}
