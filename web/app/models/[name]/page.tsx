import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { ApiError, registryRead } from "@/lib/api";
import { ApiUnavailable, Bar, Badge, Card, PageTitle } from "@/components/ui";
import { label, num, shortSha } from "@/lib/format";
import type { AliasEvent, ModelSummary, VersionDetail, VersionSummary } from "@/lib/types";
import { VersionCompare } from "./compare";

type Props = { params: Promise<{ name: string }> };

// Prerendered, refreshed in the background (lib/api.ts: REGISTRY_TTL_SECONDS).
export const revalidate = 300;

/** Build a page for each registered model; any other name is rendered on its first visit. */
export async function generateStaticParams(): Promise<{ name: string }[]> {
  const models = await registryRead<ModelSummary[]>("/models").catch(() => null);
  return (models ?? []).map((m) => ({ name: m.name }));
}

/** A secondary read: the page still renders without it if the API says 404. */
async function optional<T>(read: Promise<T | null>): Promise<T | null> {
  try {
    return await read;
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  return { title: (await params).name };
}

export default async function ModelPage({ params }: Props) {
  const { name } = await params;
  let versions: VersionSummary[] | null;
  try {
    versions = await registryRead<VersionSummary[]>(`/models/${encodeURIComponent(name)}/versions`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) notFound();
    throw e;
  }
  if (versions === null) return <ApiUnavailable />;
  const prodRef = versions.find((v) => v.aliases.includes("production"))?.version ?? versions[0]?.version;
  const [detail, history] = await Promise.all([
    prodRef ? optional(registryRead<VersionDetail>(`/models/${name}/versions/${prodRef}`)) : null,
    optional(registryRead<AliasEvent[]>(`/models/${name}/aliases/history`)),
  ]);
  const importance = detail?.permutation_importance ?? [];
  const maxImp = Math.max(0, ...importance.map((i) => i.importance));

  return (
    <>
      <PageTitle title={name} subtitle={`${versions.length} registered version(s)`} />

      <Card className="overflow-x-auto">
        <h2 className="mb-3 font-medium">Versions</h2>
        <table className="w-full text-left text-sm">
          <thead className="text-xs text-zinc-500">
            <tr>
              <th className="py-1 pr-4">Version</th>
              <th className="pr-4">Aliases</th>
              <th className="pr-4">Created</th>
              <th className="pr-4">Git SHA</th>
              <th className="pr-4">Data SHA-256</th>
              <th className="pr-4">Artifact SHA-256</th>
            </tr>
          </thead>
          <tbody className="font-mono">
            {versions.map((v) => (
              <tr key={v.version} className="border-t border-zinc-100 dark:border-zinc-800">
                <td className="py-1.5 pr-4">v{v.version}</td>
                <td className="pr-4 font-sans">
                  <span className="flex gap-1">
                    {v.aliases.map((a) => (
                      <Badge key={a} tone={a === "production" ? "green" : "amber"}>
                        {a}
                      </Badge>
                    ))}
                  </span>
                </td>
                <td className="pr-4">{v.created_at.slice(0, 19).replace("T", " ")}</td>
                <td className="pr-4">{shortSha(v.git_sha)}</td>
                <td className="pr-4">{shortSha(v.data_sha256)}</td>
                <td className="pr-4">{shortSha(v.artifact_sha256)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-3 text-xs text-zinc-500">
          Promote / roll back with an admin key: <code className="font-mono">POST /models/{name}/aliases/production</code>{" "}
          or <code className="font-mono">modelhub promote {name} &lt;version&gt;</code>.
        </p>
      </Card>

      <div className="mt-4">
        <VersionCompare model={name} versions={versions} />
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        {importance.length > 0 ? (
          <Card>
            <h2 className="mb-1 font-medium">Permutation importance (v{prodRef}, test split)</h2>
            <p className="mb-3 text-xs text-zinc-500">Increase in MAE ($) when a feature is shuffled.</p>
            <ul className="space-y-1.5 text-sm">
              {importance.slice(0, 12).map((i) => (
                <li key={i.feature} className="grid grid-cols-[10rem_1fr_4rem] items-center gap-2">
                  <span className="truncate">{label(i.feature)}</span>
                  <Bar value={i.importance} max={maxImp} />
                  <span className="text-right font-mono text-xs">{num(i.importance, 0)}</span>
                </li>
              ))}
            </ul>
          </Card>
        ) : null}
        {detail?.evaluation_note ? (
          <Card>
            <h2 className="mb-1 font-medium">How this model is evaluated</h2>
            <p className="text-sm text-zinc-700 dark:text-zinc-300">{detail.evaluation_note}</p>
          </Card>
        ) : null}
        <Card>
          <h2 className="mb-2 font-medium">Alias history</h2>
          {history && history.length > 0 ? (
            <ul className="space-y-1 text-sm">
              {history.map((h, i) => (
                <li key={i} className="font-mono text-xs">
                  {h.at.slice(0, 19).replace("T", " ")} {h.action} {h.alias}: {h.from_version ?? "—"} → v
                  {h.to_version}
                  {h.actor ? ` by ${h.actor}` : ""}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-zinc-500">No alias moves yet.</p>
          )}
        </Card>
        {detail?.data_stats ? (
          <Card>
            <h2 className="mb-2 font-medium">Training data</h2>
            <pre className="overflow-x-auto font-mono text-xs">{JSON.stringify(detail.data_stats, null, 2)}</pre>
          </Card>
        ) : null}
      </div>
    </>
  );
}
