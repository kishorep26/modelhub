import { ApiUnavailable, PageTitle } from "@/components/ui";
import { WarmApi } from "@/components/warm-api";
import { registryRead } from "@/lib/api";
import { pageMetadata } from "@/lib/site";
import type { SchoolFeatureSpec, VersionDetail } from "@/lib/types";
import { SchoolForm } from "./form";

// Prerendered, refreshed in the background (lib/api.ts: REGISTRY_TTL_SECONDS).
export const revalidate = 300;

export const metadata = pageMetadata(
  "School recommendations",
  "Pick one of 220 Phoenix-area schools and find the most similar ones on academic, demographic and spending features.",
  "/predict/schools",
);

export default async function SchoolsPage() {
  const v = await registryRead<VersionDetail>("/models/school-recommender/versions/production");
  const spec = v?.feature_spec as SchoolFeatureSpec | null | undefined;
  return (
    <>
      <WarmApi />
      <PageTitle
        title="Find similar schools"
        subtitle="Pick a school you know; the recommender finds the most similar of 220 Phoenix-area schools on standardised academic, demographic and spending features, optionally restricted by hard filters."
      />
      {spec ? <SchoolForm spec={spec} /> : <ApiUnavailable />}
    </>
  );
}
