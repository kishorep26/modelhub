# ModelHub

A small model training, registry and serving platform. Its first two tenants are rebuilt
versions of two of my earlier student projects: a car-price regressor and a school
recommender. The ML is intentionally modest. The point of the project is the engineering
around it: reproducible, gated training; a versioned registry with promote and rollback;
a typed, authenticated, observable serving API; and a frontend.

```mermaid
flowchart LR
  subgraph Training ["Training (CLI / CI)"]
    C[configs/*.yaml] --> V[pandera data contracts]
    V --> T[pipelines: CV, baselines, held-out test]
    T --> G{metric gate<br/>floors + regression vs reference}
  end
  G -- pass --> R[(Registry<br/>Postgres: versions, metrics, data SHA, git SHA, aliases, alias events)]
  G -- pass --> S[(Artifact store<br/>skops files, SHA-256 verified)]
  subgraph Serving ["FastAPI"]
    A[auth: hashed API keys + roles] --> RL[token-bucket rate limit]
    RL --> MC[model cache<br/>alias → version, LRU]
    MC --> F[flavors: car_price_rf, school_knn<br/>Pydantic v2 schemas + explanations]
  end
  R --> MC
  S --> MC
  F --> L[(prediction_logs)]
  F --> P[/metrics: Prometheus/]
  F --> O[OpenTelemetry spans → OTLP]
  L --> D[drift job: PSI vs training profile] --> DR[(drift_reports)]
  W[Next.js web] -->|server-side, key never in browser| A
  P --> GF[Grafana dashboard]
```

## What is in here

| Area | What exists |
|---|---|
| Training | Config-driven pipelines (`configs/*.yaml`), fixed seeds, pandera validation of raw CSVs, group-aware train/test split + 5-fold CV, baselines, metric gate. |
| Registry | Self-built on Postgres (SQLAlchemy 2). Versions store metrics, params, data SHA-256, git SHA, feature spec and a drift reference profile. `production`/`staging` aliases with an append-only alias-event log, which also drives rollback. |
| Artifacts | [skops](https://skops.readthedocs.io) files in a content-addressed local store. SHA-256 is verified before every load, and only allow-listed types are instantiated. |
| Serving | FastAPI: `POST /models/{name}/versions/{version-or-alias}/predict` and `/predict/batch`, a Pydantic v2 schema per model, `?explain=true`, API keys (SHA-256 hashed, `predict`/`admin` roles), per-key token-bucket rate limiting, prediction logging to Postgres, `/healthz` + `/readyz`. |
| Ops | Prometheus metrics, a provisioned Grafana dashboard, OpenTelemetry tracing (OTLP/HTTP, Jaeger in compose), PSI drift job, Dockerfile + docker-compose, GitHub Actions CI, Fly.io config. |
| Web | Next.js 16 + React 19 + Tailwind 4 + TypeScript: model catalog, version comparison, interactive forms for both models with explanations, monitoring view. |
| Quality | 49 pytest tests (unit + integration; SQLite locally, Postgres in CI), 96% line coverage, ruff, mypy, ESLint, TypeScript 7 `tsc`, `pip-audit`, `npm audit`. |

## The two tenants

### `car-price`: random-forest regression (UCI Automobile data, 1985 list prices)

Held-out results for v1 (`configs/car_price.yaml`, seed 42), as stored in the registry:

| | Test R² | Test MAE | 5-fold CV R² (train split) |
|---|---|---|---|
| Random forest (served) | **0.938** | **$1,153** | 0.904 ± 0.061 |
| Ridge baseline (same preprocessing) | 0.932 | $1,253 | 0.829 ± 0.106 |
| Predict-the-median baseline | −0.013 | $4,138 | −0.161 |

Train R² is 0.989, so the forest does overfit; the gap to CV is reported, not hidden. The
test split is only 39 cars, so the Ridge/forest difference on test is within noise. CV
favours the forest more clearly. Per-prediction explanations use an exact tree-path
(Saabas) decomposition, `base_value + Σ contributions == prediction`. It is cheap and
dependency-free, but less theoretically sound than TreeSHAP; see `src/modelhub/explain.py`.

### `school-recommender`: content-based "schools like this one" (220 Phoenix-area schools)

Standardised academic, demographic and spending features with euclidean k-NN, plus optional
hard filters (city, grade levels served, minimum state letter grade). There is no
user-feedback ground truth, so it is evaluated with **proxy metrics on held-out folds**:
the index is fit on 4/5 of the schools, and the other 1/5 are the queries.

| k = 5, 5-fold | Model | Random recommendations |
|---|---|---|
| Same state letter grade as the query | **0.655** | 0.377 |
| Jaccard overlap of grade levels served | **0.952** | 0.542 |
| Same city (city is *not* a feature) | 0.227 | 0.163 |

These numbers show the recommender returns schools that resemble the query school. They do
not show that the recommendations are good for any particular family.

## What I changed from the original projects (and why)

Originals: `automobile-price-prediction` and `school-recommendation-system` (Flask apps, Render free tier).

1. **Car price: the target was imputed.** Missing `price` values (4 rows) were filled with
   the mean price, so 2 of the 41 "test" labels were fabricated. Those rows are now dropped.
   `scripts/replicate_original.py` re-runs the original recipe. It reported test R² 0.934;
   the same model scored on real-priced test rows only gets R² 0.951 / MAE $1,383. The bug
   did not inflate the score in this case, but the reported number was partly measured
   against made-up labels.
2. **Car price: preprocessing statistics leaked across the split.** Mean imputation and
   LabelEncoders were fit on all rows before splitting. Imputation and one-hot encoding now
   live inside the sklearn `Pipeline`, so they are fit on training folds only.
3. **Car price: unknown categories were silently encoded as 0.** In the original API, an
   unseen `make` became whichever make had code 0 (alfa-romero). Now Pydantic rejects unknown
   values with a 422, and the encoder ignores unknowns if any slip through.
4. **Car price: near-duplicate leakage.** 7 rows share identical features with another row.
   Splits and CV folds now group on a feature hash, so a duplicate can't sit in both train
   and test.
5. **Car price: one 80/20 split, no baseline, train R² shown in the UI.** Now 5-fold CV, two
   baselines, a held-out test set, and a CI gate.
6. **School recommender: the "classifiers" could not learn anything.** KNN, RandomForest
   (5 trees) and SVM classifiers were trained with `School_name` as the label: 220 classes
   with one example each. The "RF recommendations" were mostly arbitrary, and accuracy was
   never measured. The problem is now framed as similarity search and evaluated against a
   random baseline.
7. **School recommender: zipcode was label-encoded and fed in as a number**, so 85004 vs
   85396 became a "distance". Location is now a hard filter (city), not a feature.
8. **School data contains placeholder values.** 83/220 schools have per-pupil expenditure of
   exactly 10028.44, and several demographic-percentage columns have exactly 10.0 in 48–139
   rows (likely fill values in the coursework CSV). They are treated as missing and
   median-imputed per training fold. The two columns where most values are placeholders
   were dropped.
9. **Pickle artifacts.** Unpickling a model file runs arbitrary code if the file is
   malicious, and the earlier Vercel port broke on sklearn version mismatches. Artifacts
   are now skops files: loading refuses any type not on an explicit allow-list (tested
   with a crafted artifact), and SHA-256 is checked against the registry before load.
10. **Debug mode in production.** The school app ran `app.run(debug=True)`. Gone; the API
    runs under uvicorn.

## Registry choice: self-built on Postgres instead of MLflow

MLflow would add a tracking server, its own database schema and UI, and an artifact proxy.
That is a second always-on service to host, which works against the hosting goal (one small
always-on machine). The registry operations needed here are few: versions with metadata,
two aliases, promote, rollback, and an audit log. They fit in ~250 lines over four
Postgres tables I can test directly. The trade-off: no experiment-tracking UI and no
MLflow model flavors. If the project grew to many models or many experiments per model,
switching to MLflow's registry (it has aliases too) would be reasonable, and the `Registry`
class is the seam where that change would go.

## Running it

### Docker (one command; not run on my machine, see Limitations)

```bash
docker compose up --build
# web http://localhost:3000 · API docs http://localhost:8000/docs · Grafana http://localhost:3001
# Prometheus http://localhost:9090 · Jaeger http://localhost:16686
docker compose run --rm drift        # drift job on demand
```

On first start the API trains and registers both models (`modelhub bootstrap`), then serves.

### Local (what I actually ran)

```bash
python3.15 -m venv .venv && .venv/bin/pip install -c requirements.lock -e ".[dev]"
cp .env.example .env                  # point MODELHUB_DATABASE_URL at a Postgres
.venv/bin/modelhub train configs/car_price.yaml configs/school_recommender.yaml --register --alias production
.venv/bin/uvicorn modelhub.serving.main:app --port 8000
cd web && npm ci && cp .env.example .env.local && npm run build && npm start
```

### CLI

```bash
modelhub train <config>... [--register] [--alias staging|production] [--no-gate]
modelhub bootstrap <config>...        # idempotent: train only if production is missing/corrupt
modelhub promote car-price 2 [--alias production]
modelhub rollback car-price [--alias production]
modelhub list
modelhub drift --model car-price [--hours 24]
modelhub create-key <name> [--role predict|admin]   # prints the secret once; only the hash is stored
```

### API examples

```bash
K=dev-predict-key-change-me
curl -X POST "localhost:8000/models/car-price/versions/production/predict?explain=true" \
  -H "X-API-Key: $K" -H 'content-type: application/json' \
  -d '{"make":"toyota","wheel_base":95.7,"length":166.3,"width":64.4,"height":53.0,
       "curb_weight":2081,"engine_size":98,"city_mpg":30,"highway_mpg":37}'

curl -X POST localhost:8000/models/school-recommender/versions/1/predict/batch \
  -H "X-API-Key: $K" -H 'content-type: application/json' \
  -d '{"items":[{"school_name":"Accelerated Learning Center","k":3,"filters":{"levels":["high"]}}]}'

curl -X POST localhost:8000/models/car-price/aliases/production \
  -H "X-API-Key: dev-admin-key-change-me" -H 'content-type: application/json' -d '{"version":2}'
```

`GET /models`, `/models/{name}/versions`, `/models/{name}/versions/{ref}`,
`/models/{name}/schema`, `/models/{name}/aliases/history`, `/models/{name}/drift`,
`/monitoring/summary` and `/metrics` are read-only and do not need a key.

## CI

`.github/workflows/ci.yml` (written, not yet run on GitHub because there is no remote):
ruff → mypy → **train both models with warnings as errors; fail if any gated metric drops
below its floor or regresses vs `configs/reference_metrics.json`** (R²/agreement: −0.02
absolute; MAE/ratios: +5% relative) → pytest against a Postgres 18 service → `pip-audit`.
A web job runs `npm ci`, ESLint, `tsc`, `next build` and `npm audit`.

## Hosting

See [docs/hosting.md](docs/hosting.md). In short: Vercel for the web app; the API on Fly.io
with one always-on machine (`min_machines_running = 1`), models preloaded and `/readyz`
gating traffic; managed Postgres. Configured in `deploy/fly.toml`, **not deployed**.

## Measured locally (Apple Silicon laptop, Postgres 14, single uvicorn worker)

* Startup to `/readyz` 200 with both production models loaded: **2.6 s**.
* Warm request latency (curl, end to end): car-price ~15 ms, school-recommender ~2 ms;
  car-price with `explain=true` ~65 ms.
* 100 paced demo requests (`scripts/load_demo_traffic.py`): all 200, client p50 30 ms / p95 42 ms.

## Limitations (honest list)

* **Docker/compose was not run.** The Docker daemon wasn't available on the dev machine.
  The Dockerfiles, compose file, Grafana provisioning and Prometheus config are written
  but unverified. Everything else was run locally against Postgres 14 and SQLite.
* **CI has not run on GitHub** (no remote).
* **Tiny datasets** (201 cars, 220 schools): metrics carry wide uncertainty; the car test set is 39 rows.
* **The 1985 car prices are not a useful product prediction**; they are a stand-in tenant.
* **School recommender quality is only proxy-measured.**
* **Schema management uses `create_all`, not migrations.** Fine for a demo; a real
  deployment should add Alembic.
* **Single-node assumptions:** in-process rate limiter and local-filesystem artifact store
  (see docs/hosting.md).
* **Drift job:** PSI with a simulated small-sample threshold. With a few hundred requests,
  it is a smoke alarm, not a statistical guarantee. It runs on demand or from a scheduler
  you provide; no scheduler is configured.
* **Validation errors (422)** are counted in Prometheus but not written to `prediction_logs`,
  so the monitoring page's error rate covers inference-time failures only.
* The OpenTelemetry FastAPI instrumentation is only published with `0.xxbN` version numbers
  upstream; the latest is used.

## Layout

```
configs/                 training configs + reference metrics for the CI gate
data/                    the two coursework CSVs (copied unchanged)
src/modelhub/
  training/              validation (pandera), pipelines, gate, runner
  tenants/               per-model feature contracts + Pydantic request/response schemas
  serving/               FastAPI app, flavors, model cache, auth/rate limit, metrics, tracing
  monitoring/drift.py    PSI drift job
  registry.py db.py storage.py explain.py cli.py
tests/unit, tests/integration
web/                     Next.js app
deploy/                  fly.toml, start.sh, prometheus, grafana (dashboard JSON + provisioning)
scripts/                 replicate_original.py, load_demo_traffic.py
docs/hosting.md
```
