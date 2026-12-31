import type { Metadata } from "next";
import { ApiUnavailable, PageTitle } from "@/components/ui";
import { WarmApi } from "@/components/warm-api";
import { registryRead } from "@/lib/api";
import type { CarFeatureSpec, VersionDetail } from "@/lib/types";
import { CarForm } from "./form";

// Prerendered, refreshed in the background (lib/api.ts: REGISTRY_TTL_SECONDS).
export const revalidate = 300;

export const metadata: Metadata = { title: "Car price" };

export default async function CarPricePage() {
  const v = await registryRead<VersionDetail>("/models/car-price/versions/production");
  const spec = v?.feature_spec as CarFeatureSpec | null | undefined;
  const mae = Math.round(v?.metrics.test_mae ?? 0).toLocaleString("en-US");
  return (
    <>
      <WarmApi />
      <PageTitle
        title="Car price estimator"
        subtitle={
          <>
            Random forest trained on the UCI Automobile dataset (201 cars, 1985 list prices).
            {v ? ` Serving v${v.version}, test MAE about $${mae}.` : null}
          </>
        }
      />
      {spec ? <CarForm spec={spec} /> : <ApiUnavailable />}
    </>
  );
}
