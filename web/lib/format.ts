export const usd = (n: number) =>
  n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export const num = (n: number, digits = 3) =>
  Math.abs(n) >= 1000
    ? n.toLocaleString("en-US", { maximumFractionDigits: 0 })
    : n.toLocaleString("en-US", { maximumFractionDigits: digits });

export const label = (s: string) => s.replaceAll("_", " ").replaceAll("-", " ");

export const shortSha = (s: string) => s.slice(0, 8);

export const GRADE_LETTER: Record<number, string> = { 5: "A", 4: "B", 3: "C", 2: "D", 1: "F" };

/** Metrics shown on cards / comparisons, per model; first one is the headline. */
export const KEY_METRICS: Record<string, { key: string; label: string; higherIsBetter: boolean }[]> =
  {
    "car-price": [
      { key: "test_r2", label: "Test R²", higherIsBetter: true },
      { key: "cv_by_make_r2_pooled", label: "R² on unseen makers", higherIsBetter: true },
      { key: "test_mae", label: "Test MAE ($)", higherIsBetter: false },
      { key: "cv_by_make_mae", label: "MAE on unseen makers ($)", higherIsBetter: false },
      { key: "cv_r2_mean", label: "CV R² (mean)", higherIsBetter: true },
      { key: "baseline_ridge_test_r2", label: "Ridge baseline R²", higherIsBetter: true },
      { key: "baseline_dummy_median_test_mae", label: "Median baseline MAE", higherIsBetter: false },
    ],
    "school-recommender": [
      { key: "grade_agreement_at_k", label: "Grade agreement@5", higherIsBetter: true },
      { key: "level_jaccard_at_k", label: "Level Jaccard@5", higherIsBetter: true },
      {
        key: "baseline_random_grade_agreement_at_k",
        label: "Random baseline agreement",
        higherIsBetter: true,
      },
      {
        key: "grade_agreement_lift_vs_majority",
        label: "Lift vs majority baseline",
        higherIsBetter: true,
      },
    ],
  };
