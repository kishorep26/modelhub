# ModelHub

A small model training, registry and serving platform. Its first two tenants are rebuilt
versions of two of my earlier student projects: a car-price regressor and a school
recommender. The ML is intentionally modest. The point of the project is the engineering
around it: reproducible, gated training; a versioned registry with safe promote/rollback;
a typed, authenticated, observable serving API that degrades gracefully; and a frontend.

**Live demo:** <https://modelhub-web-theta.vercel.app> · **API docs:**
<https://modelhub-api-pi.vercel.app/docs>

```mermaid
flowchart LR
  subgraph Training ["Training (CLI / CI)"]
    C[configs/*.yaml] --> V[pandera data contracts]
    V --> T[pipelines: CV, baselines, held-out test]
    T --> G{metric gate<br/>floors + regression vs reference}
  end
  G -- pass --> R[(Registry<br/>Postgres: versions, metrics, data SHA, git SHA,<br/>runtime + schema fingerprints, aliases, alias events)]
  G -- pass --> S[(Artifact store<br/>skops files addressed by SHA-256)]
  subgraph Serving ["FastAPI"]
    A[auth: HMAC-hashed API keys + roles] --> RL[token-bucket rate limit]
    RL --> MC[model cache<br/>alias → version, single-flight, pinned]
    MC --> F[flavors: car_price_rf, school_knn<br/>Pydantic v2 schemas + explanations]
  end
  R --> MC
  S --> MC
  F --> Q[bounded log queue] --> L[(prediction_logs)]
  F --> P[/metrics: Prometheus, bearer token/]
  F --> O[OpenTelemetry spans → OTLP]
  L --> D[drift job: PSI vs training profile] --> DR[(drift_reports)]
  W[Next.js web] -->|server-side, key never in browser| A
  P --> GF[Grafana dashboard]
```

## What is in here

| Area | What exists |
|---|---|
| Training | Config-driven pipelines (`configs/*.yaml`), fixed seeds, pandera validation of raw CSVs, train/test split grouped on exact-duplicate rows, 5-fold CV, baselines, a held-out-manufacturer stress test, and a metric gate (NaN fails). Any library warning during training is an error. |
| Registry | Self-built on Postgres (SQLAlchemy 2). Each version stores metrics, params, data SHA-256, git SHA, feature spec, drift reference profile, library versions and a fingerprint of the request/response schema. `production`/`staging` aliases move through an append-only event log. Rollback replays it as a stack, alias moves are compare-and-swap (plus `FOR UPDATE` on Postgres), and no-op promotes are rejected. |
| Artifacts | [skops](https://skops.readthedocs.io) files stored under their own SHA-256 (`sha256/<digest>/model.skops`). Each load reads the bytes once, checks the hash, scans the types against an allow-list, and deserializes those same bytes. Three backends: a local folder, a private Vercel Blob store, and any S3-compatible bucket. |
| Serving | FastAPI: `POST /models/{name}/versions/{version-or-alias}/predict` and `/predict/batch`, a Pydantic v2 schema per model plus per-version checks (e.g. categories unseen in training → 422), `?explain=true`, API keys (HMAC-SHA256 with a server-side pepper, `predict`/`admin` roles, 30 s cache, revocable), per-key token buckets, async prediction logging, `/healthz` + `/readyz`. |
| Safety | Promote/rollback load and verify the target before the alias moves. A tampered or missing artifact gets a 409 and production keeps serving. Artifacts built with a different scikit-learn minor version or request schema are refused at load. |
| Resilience | If Postgres goes away, already-resolved aliases and already-verified keys keep working (and are counted). Unknown keys get 503, not 500. `/readyz` reports `degraded` instead of failing. Prediction logs go through a bounded queue that drops (and counts) rows rather than blocking requests. |
| Ops | Prometheus metrics, a provisioned Grafana dashboard, OpenTelemetry tracing (OTLP/HTTP, Jaeger in compose), drift job (on demand, admin endpoint, daily cron), Alembic migrations, Dockerfile + docker-compose, GitHub Actions CI. |
| Kubernetes | A Helm chart and a Terraform module ([docs/kubernetes.md](docs/kubernetes.md)), run on a real cluster: stateless API pods behind an autoscaler, migrations that are safe to run from every replica at once, non-root pods admitted under the `restricted` Pod Security Standard. Restarting every pod under 30 requests/s failed **0 of 9,000 requests** over 4 runs; with the shutdown delay removed, 3–4% failed. |
| Deployment | Free public demo live on Vercel since 2026-11-28 ([docs/deploy.md](docs/deploy.md)): the API as a Python Function (pandas-free serving bundle, ~352 MB of 500 MB), Neon Postgres, a private Vercel Blob store for artifacts, Postgres-backed per-visitor rate limits, daily cron. An always-on Fly.io/Docker path is also configured, but not deployed. |
| Web | Next.js 16 + React 19 + Tailwind 4 + TypeScript: model catalog, version comparison, interactive forms for both models with explanations, monitoring view. Registry pages are prerendered and refreshed in the background, so a visitor never waits for a cold API ([First visit](#first-visit-on-a-cold-demo)). |
| Quality | 124 pytest tests (unit + integration; SQLite locally, Postgres 18 and a real S3-compatible server for the full run and in CI), 93% line coverage, ruff, mypy, ESLint, TypeScript 7 `tsc`, `helm lint`, kubeconform, `shellcheck`, `pip-audit`, `npm audit`. |

## The two tenants

### `car-price`: random-forest regression (UCI Automobile data, 1985 list prices)

Results for v1 (`configs/car_price.yaml`, seed 42), as stored in the registry:

| | Test R² | Test MAE | 5-fold CV R² (train split) | Held-out manufacturer (5 repeats) |
|---|---|---|---|---|
| Random forest (served) | **0.938** | **$1,153** | 0.904 ± 0.061 | pooled R² 0.76 (lowest repeat 0.71), MAE $2,405, worst single fold −0.90 |
| Ridge baseline (same preprocessing) | 0.932 | $1,253 | 0.829 ± 0.106 | pooled R² 0.63, MAE $3,507 |
| Predict-the-median baseline | −0.013 | $4,138 | −0.161 | — |

How to read this:
* The headline split only keeps *exact* duplicate rows together. 25 of the 39 test cars
  share make, engine size and wheelbase with a training car, so 0.94 / $1.15k measures
  "price a variant of a model line we've seen".
* Holding out whole manufacturers is the pessimistic bound: MAE roughly doubles. The
  estimate is unstable, because it depends heavily on which makes share a fold. The
  per-fold-mean R² ranges from 0.09 to 0.74 across fold assignments, and single folds go
  as low as −1.0.
* Train R² is 0.989, so the forest overfits.
* The test set is 39 cars, so Ridge vs forest on test is within noise.
* Per-prediction explanations use the tree-path (Saabas) decomposition. Contributions are
  returned unrounded, and `base_value + Σ contributions` equals the model's unrounded
  prediction to ~1e-11. `predicted_price` is that value rounded to cents. Saabas values
  are cheap and dependency-free, but less theoretically sound than TreeSHAP (see
  `src/modelhub/explain.py`).

### `school-recommender`: content-based "schools like this one" (220 Phoenix-area schools)

Standardised academic, demographic and spending features with euclidean k-NN, plus optional
hard filters (city, grade levels served, minimum state letter grade). There is no
user-feedback ground truth, so it is evaluated with **proxy metrics on held-out folds**:
the index is fit on 4/5 of the schools, and the other 1/5 are the queries.

Each proxy target is scored with an index that **excludes that attribute from its
features**. Otherwise the metric is circular: an index built on `school_grade` trivially
returns same-grade schools. With only grade + level flags as features, "agreement" is
0.945/0.992.

| k = 5, 5-fold | Model | "Typical schools" baseline | Random |
|---|---|---|---|
| Same state letter grade (index without `school_grade`) | **0.554** | 0.473 | 0.377 |
| Jaccard of grade levels served (index without level flags) | **0.767** | 0.635 | 0.542 |
| Same city (city is never a feature) | 0.227 | 0.205 | 0.163 |
| *Circular, for reference: grade / levels with those features in the index* | *0.655 / 0.952* | | |

The "typical schools" baseline always recommends schools with the training fold's most
common grade and level profile. The model beats it by 17–21%, which is a modest margin.
These numbers show that recommendations resemble the query school on attributes the
index didn't see. They do not show that recommendations are good for any particular family.

## What I changed from the original projects (and why)

Originals: `automobile-price-prediction` and `school-recommendation-system` (Flask apps, Render free tier).

1. **Car price: the target was imputed.** Missing `price` values (4 rows) were filled with
   the mean price, so 2 of the 41 "test" labels were fabricated. Those rows are now dropped.
   `scripts/replicate_original.py` re-runs the original recipe. It reported test R² 0.934;
   the same model scored on real-priced test rows only gets R² 0.951 / MAE $1,383. The bug
   did not inflate the score in this case, but the reported number was partly measured
   against made-up labels.
2. **Car price: preprocessing statistics leaked across the split.** Mean imputation and
   LabelEncoders were fit on all rows before splitting. Both now live inside the sklearn
   `Pipeline`, so they are fit on training folds only.
3. **Car price: unknown categories were silently encoded as 0.** In the original API, an
   unseen `make` became whichever make had code 0 (alfa-romero). Now unknown values get a
   422, including values the schema allows but this version never trained on
   (`renault` only appears in test rows; `dohcv` has no rows at all).
4. **Car price: exact duplicates.** 7 rows have identical features to another row. Splits
   and CV group on a feature hash, so exact duplicates can't straddle train/test.
   Near-duplicates still can, which is why the held-out-manufacturer numbers above exist.
5. **Car price: one 80/20 split, no baseline, train R² shown in the UI.** Now 5-fold CV, two
   baselines, a held-out test set, a held-out-make stress test and a CI gate.
6. **School recommender: the "classifiers" could not learn anything.** KNN, RandomForest
   (5 trees) and SVM classifiers were trained with `School_name` as the label: 220 classes
   with one example each. The "RF recommendations" were mostly arbitrary, and accuracy was
   never measured. The problem is now framed as similarity search, with non-circular proxy
   metrics against random and "typical schools" baselines.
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
   with a crafted artifact), checks SHA-256 against the registry, and refuses artifacts
   built with a different scikit-learn minor version or request schema.
10. **Debug mode in production.** The school app ran `app.run(debug=True)`. Gone; the API
    runs under uvicorn.

## Registry choice: self-built on Postgres instead of MLflow

MLflow would add a tracking server, its own database schema and UI, and an artifact proxy.
That is a second always-on service to host, which works against the hosting goal (one small
always-on machine). The registry operations needed here are few: versions with metadata,
two aliases, promote, rollback, and an audit log. They fit in four Postgres tables I can
test directly, including what happens under concurrent promotes. The trade-off: no
experiment-tracking UI and no MLflow model flavors. If the project grew to many models or
many experiments per model, switching to MLflow's registry (it has aliases too) would be
reasonable, and the `Registry` class is the seam where that change would go.

## Running it

### Vercel (free public demo)

Exact steps and every environment variable: [docs/deploy.md](docs/deploy.md). In short, there
are two Vercel projects (API at the repo root, `web/`), plus Neon and a private Blob store.
`modelhub db upgrade` and `modelhub train … --register --alias production` run from your
machine against the production database and Blob store. Training never runs on Vercel.

### Docker

```bash
docker compose up --build
# web http://localhost:3000 · API docs http://localhost:8000/docs · Grafana http://localhost:3001
# Prometheus http://localhost:9090 · Jaeger http://localhost:16686
docker compose run --rm drift        # drift job on demand
```

On first start the API trains and registers both models (`modelhub bootstrap`), then
serves. If bootstrap fails, the API still starts with whatever is loadable.

The API image was built and run on its own (about 36 s from `docker run` to `/readyz` 200,
including training both models; the server process runs as uid 10001). The full compose
stack with the web app, Grafana, Prometheus and Jaeger has still not been run, see
Limitations.

### Kubernetes

```bash
make k8s-up IMAGE_TAG=dev     # build the image; install API x2, Postgres and an object store
make k8s-test IMAGE_TAG=dev   # helm test, then restart every API pod under load
```

A Helm chart ([deploy/helm/modelhub](deploy/helm/modelhub)) and a Terraform module
([deploy/terraform](deploy/terraform)). How it is put together, why, and what was measured:
[docs/kubernetes.md](docs/kubernetes.md).

### Local (what I actually ran)

```bash
python3.14 -m venv .venv && .venv/bin/pip install -c requirements.lock -e ".[dev]"   # [dev] includes [train]
cp .env.example .env                  # point MODELHUB_DATABASE_URL at a Postgres
.venv/bin/modelhub db upgrade         # optional locally (dev creates tables itself)
.venv/bin/modelhub bootstrap configs/car_price.yaml configs/school_recommender.yaml
.venv/bin/uvicorn modelhub.serving.main:app --port 8000
cd web && npm ci && cp .env.example .env.local && npm run build && npm start
```

### CLI

```bash
modelhub train <config>... [--register] [--alias staging|production] [--no-gate]
modelhub bootstrap <config>...        # idempotent: train only if production isn't loadable
modelhub promote car-price 2 [--alias production]
modelhub rollback car-price [--alias production]   # undo the last promote; repeatable
modelhub list
modelhub drift --model car-price [--hours 24]
modelhub create-key <name> [--role predict|admin]   # prints the secret once; only an HMAC is stored
modelhub revoke-key <name>            # running APIs stop accepting it within 30 s
modelhub prune-logs --days 30         # prediction-log retention
modelhub db upgrade|current|check     # Alembic migrations (direct/unpooled URL)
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

Without a key: `GET /models`, `/models/{name}/versions[/{ref}]`, `/models/{name}/schema`,
`/healthz`, `/readyz`.

With any key: `/monitoring/summary?hours=1..720`, `/models/{name}/drift`, and
`/models/{name}/aliases/history` (the acting key's name is only shown to admin keys).

`/metrics` needs `Authorization: Bearer $MODELHUB_METRICS_TOKEN` or an admin key.

Status codes: bad version refs and unknown aliases are 404. An unloadable artifact is 503
on predict and 409 on promote/rollback. A database outage without a cached answer is 503.

## CI

`.github/workflows/ci.yml` runs on every push to `main` and on pull requests:
1. ruff, then mypy.
2. **Train both models with warnings as errors.** Fail if any gated metric is non-finite,
   below its floor, or regresses vs `configs/reference_metrics.json` (R²/agreement: −0.02
   absolute; MAE/ratios: +5% relative).
3. pytest against a Postgres 18 service and a real S3-compatible server, including a
   concurrent-promote test, six concurrent `db upgrade` processes on an empty database,
   and `alembic upgrade` + `check` (migrations match the models).
4. `pip-audit`.

A web job runs `npm ci`, ESLint, `tsc`, `next build` and `npm audit`.

A Kubernetes job lints the chart, validates every rendered manifest against the Kubernetes
schemas, validates the Terraform module, builds the image, installs the chart on a kind
cluster, runs `helm test`, and then restarts every API pod under load and fails if a
single request fails. In its first run on GitHub, 2,250 of 2,250 requests succeeded while
every API pod was restarted (p50 7.1 ms, p99 383 ms).

## Hosting

The free demo is all Vercel ([docs/deploy.md](docs/deploy.md)): Next.js, a Python Function
serving the API, Neon Postgres, and Vercel Blob. Unlike Render's free tier, nothing has to
boot a container or reinstall packages, but cold starts are not zero; the next section is
about keeping them away from the visitor. [docs/hosting.md](docs/hosting.md) compares this
with an always-on Fly.io machine (no cold starts, a few dollars a month,
Prometheus/Grafana), which is configured but not deployed.

### First visit on a cold demo

On the free tier the functions go cold and the database suspends when nobody is visiting,
and the first visitor after that is usually the only one who matters: someone following a
link from a resume. Measured on the hosted demo on 2026-12-30, that first visit took
**11.3 s** (one sample; the next three took 0.5 s). The page was rendered per request and
waited for the API, and a new API instance imported scikit-learn and downloaded, verified
and loaded both production models before answering anything, even the catalog.

Two changes take that wait out of page loads:

* **The API starts lazily in serverless mode.** A new instance answers registry reads
  straight away. A model is loaded on its first prediction, or ahead of it through
  `POST /warm`. scikit-learn is imported when a model is loaded, not when the app is;
  `tests/unit/test_cold_start.py` fails if that regresses. Containers still preload at
  startup, where there is no visitor waiting.
* **Registry pages are prerendered** (catalog, model pages, both prediction forms) and
  refreshed in the background every 5 minutes. They are served from the CDN without
  calling the API. If a refresh fails, the last good page stays; an "API unavailable" page
  is never cached at runtime. When a visitor arrives, the page sends one background
  `POST /api/warm`, so the model loads while they read and fill in the form. Monitoring is
  the one live page; it shows its frame immediately and streams the numbers in.

The trade-off: after a promote or rollback, the web pages can show the old version's
metrics and form choices for up to 5 minutes. Predictions always use the current alias,
and a value the new version doesn't accept is rejected with a clear 422.

Measured locally on 2026-12-30 (dev venv, SQLite, `next start`; no network, so these show
the work removed, not Vercel's latency):

| | Before | After |
|---|---|---|
| `import modelhub.serving.app` | 1.9 s (scikit-learn 0.9 s) | 0.45 s |
| New process, serverless mode, to first `GET /models` answer (4 runs) | 2.0–5.8 s | 0.44–0.53 s |
| Catalog, model and form pages through `next start` | rendered per request | under 10 ms from cache, also with the API stopped |
| `POST /api/warm` on a cold API (loads both models) | n/a | 2.1 s, in the background |
| First prediction after the warm-up, through the web proxy | n/a | 66 ms |

The first-visit time on Vercel after this change has not been measured yet.

## Measured locally (Apple Silicon laptop, single uvicorn worker)

Container-style API (Postgres 14, background log queue, in-process rate limits):
* Startup to `/readyz` 200 with both production models loaded: **2.9 s**.
* Warm request latency (curl, end to end): car-price ~15 ms, with `explain=true` ~45–55 ms;
  school-recommender ~3 ms.
* 100 paced demo requests (`scripts/load_demo_traffic.py`): all 200, client p50 23 ms / p95 63 ms.

Vercel-style simulation (PostgreSQL 18, a venv with only the serving dependencies (no
pandas), uvicorn `--lifespan off`, `MODELHUB_ENV=prod`, NullPool, DB rate limits, inline logs;
see docs/deploy.md):
* Runtime dependency bundle for Linux (manylinux, cp314): **352 MB** without pandas, 436 MB
  with it (Vercel's limit is 500 MB).
  These two were measured before the lazy start described under
  [First visit](#first-visit-on-a-cold-demo), when a new instance imported scikit-learn
  and loaded both models up front:
* `import index` (builds the app): 1.2–1.3 s once bytecode is cached; 12.4 s the very first
  time.
* First request on a fresh process (creates keys, resolves aliases, loads both models): 0.29 s.
  Then car-price ~18 ms and school-recommender ~9 ms, including the Postgres rate-limit check
  and the inline log write.
* Through `next start`, both prediction forms' API calls and the monitoring page work. A
  visitor IP gets 429 after its burst while another IP is unaffected. `/cron/daily` and the
  admin endpoints refuse requests without credentials, and nothing admin-only is reachable
  through the web app.

## Limitations (honest list)

* **The hosted demo is free-tier serverless.** Functions go cold and the database suspends
  when idle. Page loads no longer wait for that (see
  [First visit](#first-visit-on-a-cold-demo)), but a prediction sent before the background
  warm-up has finished still pays for the model load, and the monitoring page waits for
  the API. Cold-start time on Vercel has one measurement, taken before the lazy start;
  Neon wake-up and Blob latency have not been measured separately. In the test suite the
  Blob backend runs against a fake SDK client; the real store is only exercised by the
  deployed demo.
* **The full compose stack and the Fly start path were not run.** The API image is built
  and run, alone and on Kubernetes, and `deploy/start.sh` works as a non-root user. What
  is still unverified: the compose file as a whole (web image, Grafana provisioning,
  Prometheus config, Jaeger) and the root→uid 10001 volume `chown` that only Fly.io needs.
* **Kubernetes was tested on one node.** See [docs/kubernetes.md](docs/kubernetes.md#not-verified)
  for what was only rendered and schema-checked (network policies, ServiceMonitor,
  Ingress) and what was never tried (real AWS S3, a managed cluster).
* **Tiny datasets** (201 cars, 220 schools): metrics carry wide uncertainty. The car test
  set is 39 rows, and generalization to unseen manufacturers is much worse than the
  headline.
* **The 1985 car prices are not a useful product prediction**; they are a stand-in tenant.
* **School recommender quality is only proxy-measured**, and it beats a "typical schools"
  baseline by a modest 17–21%.
* **Rate limiting:** the Postgres-backed limiter (Vercel) costs a database round trip per
  prediction and fails open if the database is unreachable. Per-visitor buckets key on the
  IP Vercel reports, so visitors behind one NAT share a bucket. The in-process limiter
  (Docker) is per process.
* **`/metrics` on Vercel is per function instance**: it doesn't aggregate and resets when
  instances recycle. The DB-backed `/monitoring/summary` is what the demo's monitoring page
  uses.
* **Drift job:** controls false alarms, but needs ≥200 logged requests per feature before
  it says anything, and has limited power. A 0.5 SD mean shift at n=200 is caught ~60% of
  the time in simulation; a 1 SD shift ~100%. It runs on demand, via the admin endpoint, or
  from the daily Vercel cron.
* **Prediction logs store full request inputs** (no PII in these datasets). Use
  `modelhub prune-logs` for retention. Validation errors (422) are counted in Prometheus
  but not logged.
* **Alias and key caches:** promotes and revocations made on another replica take effect
  within 5 s (aliases) and 30 s (keys). During a DB outage, revocations can't propagate
  at all.
* The OpenTelemetry FastAPI instrumentation is only published with `0.xxbN` version numbers
  upstream; the latest is used.

## Layout

```
configs/                 training configs + reference metrics for the CI gate
data/                    the two coursework CSVs (copied unchanged)
src/modelhub/
  training/              validation (pandera), pipelines, gate, runner
  tenants/               per-model feature contracts, Pydantic schemas, schema/runtime fingerprints
  serving/               FastAPI app, flavors, model cache, auth/rate limit, log queue, metrics, tracing
  monitoring/drift.py    PSI drift job
  migrations/            Alembic environment + versions (0001 initial schema)
  registry.py db.py storage.py explain.py cli.py
index.py, vercel.json    Vercel Python Function entrypoint + config (API project)
tests/unit, tests/integration
web/                     Next.js app (separate Vercel project)
deploy/                  fly.toml, start.sh, prometheus, grafana (dashboard JSON + provisioning)
deploy/helm/modelhub/    Helm chart (API, autoscaler, jobs, optional demo Postgres + object store)
deploy/terraform/        Terraform/OpenTofu module: namespace, secrets, Helm release
scripts/                 replicate_original.py, load_demo_traffic.py, loadgen.py, k8s_rollout_check.sh
docs/deploy.md           Vercel deployment (steps, env vars, limits)
docs/hosting.md          hosting options compared; Fly.io alternative
docs/kubernetes.md       Kubernetes design, decisions and measurements
```

## License

MIT. See [LICENSE](LICENSE).
