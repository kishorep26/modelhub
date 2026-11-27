import type { Metadata } from "next";
import { connection } from "next/server";
import { ApiUnavailable, PageTitle } from "@/components/ui";
import { tryApi } from "@/lib/api";
import type { SchoolFeatureSpec, VersionDetail } from "@/lib/types";
import { SchoolForm } from "./form";

export const metadata: Metadata = { title: "School recommendations" };

export default async function SchoolsPage() {
  await connection();
  const v = await tryApi<VersionDetail>("/models/school-recommender/versions/production");
  const spec = v?.feature_spec as SchoolFeatureSpec | null | undefined;
  return (
    <>
      <PageTitle
        title="Find similar schools"
        subtitle="Pick a school you know; the recommender finds the most similar of 220 Phoenix-area schools on standardised academic, demographic and spending features, optionally restricted by hard filters."
      />
      {spec ? <SchoolForm spec={spec} /> : <ApiUnavailable />}
    </>
  );
}
