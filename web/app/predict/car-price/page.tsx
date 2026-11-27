import type { Metadata } from "next";
import { connection } from "next/server";
import { ApiUnavailable, PageTitle } from "@/components/ui";
import { tryApi } from "@/lib/api";
import type { CarFeatureSpec, VersionDetail } from "@/lib/types";
import { CarForm } from "./form";

export const metadata: Metadata = { title: "Car price" };

export default async function CarPricePage() {
  await connection();
  const v = await tryApi<VersionDetail>("/models/car-price/versions/production");
  const spec = v?.feature_spec as CarFeatureSpec | null | undefined;
  const mae = Math.round(v?.metrics.test_mae ?? 0).toLocaleString("en-US");
  return (
    <>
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
