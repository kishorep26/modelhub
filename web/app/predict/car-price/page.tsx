import { ApiUnavailable, PageTitle } from "@/components/ui";
import { WarmApi } from "@/components/warm-api";
import { registryRead } from "@/lib/api";
import { usd } from "@/lib/format";
import { pageMetadata } from "@/lib/site";
import type { CarFeatureSpec, VersionDetail } from "@/lib/types";
import { CarForm } from "./form";

// Prerendered, refreshed in the background (lib/api.ts: REGISTRY_TTL_SECONDS).
export const revalidate = 300;

export const metadata = pageMetadata(
  "Car price",
  "Estimate the 1985 list price of a car from its specs, with the contribution of each one. Random forest trained on the UCI Automobile dataset.",
  "/predict/car-price",
);

export default async function CarPricePage() {
  const v = await registryRead<VersionDetail>("/models/car-price/versions/production");
  const spec = v?.feature_spec as CarFeatureSpec | null | undefined;
  const mae = v?.metrics.test_mae;
  return (
    <>
      <WarmApi />
      <PageTitle
        title="Car price estimator"
        subtitle={
          <>
            Random forest trained on the UCI Automobile dataset (201 cars, 1985 list prices).
            {v ? ` Serving v${v.version}.` : null}
            {mae === undefined ? null : ` Test MAE about ${usd(mae)}.`}
          </>
        }
      />
      {spec ? <CarForm spec={spec} /> : <ApiUnavailable />}
    </>
  );
}
