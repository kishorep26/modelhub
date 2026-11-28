export type Metrics = Record<string, number>;

export interface ModelSummary {
  name: string;
  flavor: string;
  task: string;
  description: string;
  aliases: Record<string, number>;
  n_versions: number;
  production_metrics: Metrics | null;
}

export interface VersionSummary {
  model_name: string;
  version: number;
  flavor: string;
  aliases: string[];
  metrics: Metrics;
  params: Record<string, unknown>;
  data_sha256: string;
  git_sha: string;
  artifact_uri: string;
  artifact_sha256: string;
  created_at: string;
}

export interface NumericSpec {
  min: number;
  max: number;
  median: number;
}

export interface CarFeatureSpec {
  numeric: Record<string, NumericSpec>;
  categorical: Record<string, { choices: string[]; mode: string }>;
  target: { name: string; unit: string; min: number; max: number };
}

export interface SchoolFeatureSpec {
  schools: string[];
  cities: string[];
  levels: string[];
  grades: Record<string, string>;
}

export interface VersionDetail extends VersionSummary {
  feature_spec: CarFeatureSpec | SchoolFeatureSpec | null;
  permutation_importance: { feature: string; importance: number; std: number }[] | null;
  data_stats: Record<string, unknown> | null;
  evaluation_note: string | null;
}

export interface AliasEvent {
  alias: string;
  from_version: number | null;
  to_version: number;
  action: string;
  /** Only returned to admin keys; the web app uses a predict key. */
  actor?: string;
  at: string;
}

export interface CarPrediction {
  predicted_price: number;
  currency: string;
  base_value?: number;
  contributions?: { feature: string; contribution: number }[];
}

export interface SchoolMatch {
  school_name: string;
  city: string;
  zipcode: number;
  school_grade: number;
  levels: string[];
  total_students: number;
  distance: number;
  similarity: number;
  most_similar_on?: { feature: string; query_value: number; match_value: number }[];
}

export interface SchoolRecommendations {
  query_school: string;
  matches: SchoolMatch[];
  candidates_after_filters: number;
}

export interface PredictResponse<T> {
  model_name: string;
  version: number;
  request_id: string;
  prediction: T;
}

export interface MonitoringModel {
  requests: number;
  errors: number;
  items: number;
  error_rate: number;
  p50_latency_ms?: number;
  p95_latency_ms?: number;
  versions: Record<string, { requests: number; avg_latency_ms: number; max_latency_ms: number }>;
  recent_outputs: number[];
}

export interface MonitoringSummary {
  window_hours: number;
  models: Record<string, MonitoringModel>;
}

export interface DriftReport {
  model_name: string;
  version: number;
  window_start: string;
  window_end: string;
  n_samples: number;
  features: Record<
    string,
    { psi: number; threshold: number; status: string; live_mean?: number; train_mean?: number }
  >;
  drifted: string[];
  created_at: string;
}
