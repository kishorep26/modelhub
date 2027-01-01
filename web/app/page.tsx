import Link from "next/link";
import { ApiUnavailable, Badge, Card, PageTitle } from "@/components/ui";
import { registryRead } from "@/lib/api";
import { KEY_METRICS, num } from "@/lib/format";
import { pageMetadata } from "@/lib/site";
import type { ModelSummary } from "@/lib/types";

export const metadata = pageMetadata(
  "ModelHub: small models, trained, versioned and served",
  "A small model training, registry and serving platform. Two models, a car-price regressor and a school recommender, with their held-out metrics and live forms to try them.",
  "/",
);

const TRY_LINK: Record<string, string> = {
  "car-price": "/predict/car-price",
  "school-recommender": "/predict/schools",
};

// Prerendered, refreshed in the background (lib/api.ts: REGISTRY_TTL_SECONDS).
export const revalidate = 300;

export default async function CatalogPage() {
  const models = await registryRead<ModelSummary[]>("/models");
  return (
    <>
      <PageTitle
        title="Model catalog"
        subtitle="Every model is trained from a versioned config, gated on held-out metrics, and served from the registry by version or alias."
      />
      {models === null ? (
        <ApiUnavailable />
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {models.map((m) => (
            <Card key={m.name}>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <Link href={`/models/${m.name}`} className="text-lg font-semibold hover:underline">
                    {m.name}
                  </Link>
                  <p className="text-xs text-zinc-500">
                    {m.task} · flavor <code className="font-mono">{m.flavor}</code> · {m.n_versions}{" "}
                    version{m.n_versions === 1 ? "" : "s"}
                  </p>
                </div>
                <div className="flex gap-1">
                  {Object.entries(m.aliases).map(([alias, v]) => (
                    <Badge key={alias} tone={alias === "production" ? "green" : "amber"}>
                      {alias} → v{v}
                    </Badge>
                  ))}
                </div>
              </div>
              <p className="mt-3 text-sm text-zinc-700 dark:text-zinc-300">{m.description}</p>
              {m.production_metrics ? (
                <dl className="mt-4 grid grid-cols-2 gap-3 text-sm">
                  {(KEY_METRICS[m.name] ?? [])
                    .filter((k) => m.production_metrics?.[k.key] !== undefined)
                    .slice(0, 4)
                    .map((k) => (
                    <div key={k.key}>
                      <dt className="text-xs text-zinc-500">{k.label}</dt>
                      <dd className="font-mono">{num(m.production_metrics![k.key]!)}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
              <div className="mt-4 flex gap-4 text-sm">
                <Link href={`/models/${m.name}`} className="text-sky-700 hover:underline dark:text-sky-400">
                  Versions &amp; metrics
                </Link>
                {TRY_LINK[m.name] ? (
                  <Link href={TRY_LINK[m.name]!} className="text-sky-700 hover:underline dark:text-sky-400">
                    Try it
                  </Link>
                ) : null}
              </div>
            </Card>
          ))}
        </div>
      )}
    </>
  );
}
