"use client";

import { useState } from "react";
import { Card } from "@/components/ui";
import { KEY_METRICS, num } from "@/lib/format";
import type { VersionSummary } from "@/lib/types";

export function VersionCompare({ model, versions }: { model: string; versions: VersionSummary[] }) {
  const [a, setA] = useState(versions[versions.length > 1 ? 1 : 0]?.version ?? 1);
  const [b, setB] = useState(versions[0]?.version ?? 1);
  const va = versions.find((v) => v.version === a);
  const vb = versions.find((v) => v.version === b);
  const keys = KEY_METRICS[model] ?? [];
  const extra = Object.keys(vb?.metrics ?? {}).filter((k) => !keys.some((m) => m.key === k));

  const single = versions.length < 2;

  const select = (value: number, onChange: (n: number) => void, id: string) => (
    <select
      id={id}
      value={value}
      onChange={(e) => onChange(Number(e.target.value))}
      className="rounded border border-zinc-300 bg-transparent px-2 py-1 text-sm dark:border-zinc-700"
    >
      {versions.map((v) => (
        <option key={v.version} value={v.version}>
          v{v.version}
          {v.aliases.length ? ` (${v.aliases.join(", ")})` : ""}
        </option>
      ))}
    </select>
  );

  return (
    <Card className="overflow-x-auto">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h2 className="mr-2 font-medium">{single ? "Metrics" : "Compare versions"}</h2>
        {single ? null : (
          <>
            <label htmlFor="cmp-a" className="sr-only">Baseline version</label>
            {select(a, setA, "cmp-a")}
            <span className="text-sm text-zinc-500">vs</span>
            <label htmlFor="cmp-b" className="sr-only">Candidate version</label>
            {select(b, setB, "cmp-b")}
          </>
        )}
      </div>
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-zinc-500">
          <tr>
            <th className="py-1 pr-4">Metric</th>
            {single ? null : <th className="pr-4 text-right">v{a}</th>}
            <th className="pr-4 text-right">v{b}</th>
            {single ? null : <th className="text-right">Δ</th>}
          </tr>
        </thead>
        <tbody className="font-mono">
          {[...keys.map((k) => ({ ...k })), ...extra.map((k) => ({ key: k, label: k, higherIsBetter: true, minor: true }))].map(
            (k) => {
              const x = va?.metrics[k.key];
              const y = vb?.metrics[k.key];
              const delta = x !== undefined && y !== undefined ? y - x : undefined;
              const better = delta === undefined || delta === 0 ? null : (delta > 0) === k.higherIsBetter;
              const minor = "minor" in k;
              return (
                <tr key={k.key} className={`border-t border-zinc-100 dark:border-zinc-800 ${minor ? "text-xs text-zinc-500" : ""}`}>
                  <td className="py-1 pr-4 font-sans">{k.label}</td>
                  {single ? null : <td className="pr-4 text-right">{x === undefined ? "—" : num(x)}</td>}
                  <td className="pr-4 text-right">{y === undefined ? "—" : num(y)}</td>
                  {single ? null : (
                    <td
                      className={`text-right ${minor || better === null ? "" : better ? "text-emerald-600" : "text-rose-600"}`}
                    >
                      {delta === undefined ? "—" : `${delta > 0 ? "+" : ""}${num(delta)}`}
                    </td>
                  )}
                </tr>
              );
            },
          )}
        </tbody>
      </table>
    </Card>
  );
}
