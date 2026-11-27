"""Prometheus metrics. Exposed at /metrics; the Grafana dashboard queries these names."""

from prometheus_client import Counter, Gauge, Histogram

HTTP_LATENCY = Histogram(
    "modelhub_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
PREDICTIONS = Counter(
    "modelhub_predictions_total",
    "Individual predictions served (batch items count individually)",
    ["model", "version"],
)
PREDICTION_ERRORS = Counter(
    "modelhub_prediction_errors_total", "Failed prediction requests", ["model", "reason"]
)
INFERENCE_LATENCY = Histogram(
    "modelhub_inference_duration_seconds",
    "Model inference time (excludes HTTP/auth overhead)",
    ["model", "version"],
    buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1),
)
PREDICTION_VALUE = Histogram(
    "modelhub_prediction_value",
    "Distribution of the scalar output (car-price: USD; school-recommender: top-match distance)",
    ["model"],
    buckets=(0.5, 1, 2, 4, 6, 8, 5000, 7500, 10000, 15000, 20000, 30000, 45000),
)
RATE_LIMITED = Counter("modelhub_rate_limited_total", "Requests rejected by the rate limiter")
MODELS_LOADED = Gauge("modelhub_models_loaded", "Model versions resident in memory")
DRIFT_PSI = Gauge("modelhub_feature_drift_psi", "Latest PSI per feature", ["model", "feature"])
