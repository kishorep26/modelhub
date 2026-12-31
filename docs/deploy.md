# Deploying ModelHub as a free public demo on Vercel

Status: **live since 2026-11-28**: web <https://modelhub-web-theta.vercel.app>, API
<https://modelhub-api-pi.vercel.app/docs>. Everything below was checked against Vercel's
documentation on 2026-11-28, and the serving path was first exercised in a local simulation
(see "Local simulation" at the end). On Vercel, one first visit after idle has been timed
(11.3 s on 2026-12-30, before the lazy start below); Neon's wake-up time and Blob latency
have not been measured separately.

## Shape

```mermaid
flowchart LR
  B[Browser] -->|HTTPS| W["modelhub-web (Vercel, Next.js)<br/>root: web/"]
  W -->|"server-side fetch, X-API-Key (predict role)<br/>+ X-ModelHub-Client-IP"| A["modelhub-api (Vercel Python Function)<br/>root: repo, index.py"]
  A -->|pooled URL, NullPool| N[("Neon Postgres<br/>registry, keys, logs, rate-limit buckets")]
  A -->|private reads, SHA-256 verified,<br/>cached in /tmp| BL[("Vercel Blob (private)<br/>skops artifacts")]
  C[Vercel Cron, daily] -->|"GET /cron/daily<br/>Bearer CRON_SECRET"| A
  L["Your machine: modelhub CLI<br/>(train, gate, register, upload)"] -->|unpooled URL| N
  L -->|BLOB_READ_WRITE_TOKEN| BL
```

**Two projects, not one project with `services`.** I used the same layout as DocAI (API
project at the repo root, `web/` as a second project), not Helix's single project with
`vercel.json` `services`:
- **Services is in beta.** Two projects use only generally available features.
- **Secrets stay separate.** Neon, Blob, the key pepper and the admin key live only in the
  API project. The web project holds one predict-only key.
- **Independent deploys.** A frontend change doesn't rebuild the ~350 MB Python function.
- **Nothing is lost.** The browser never calls the API directly; the web app's server-side
  route handlers do, so no shared domain or CORS is needed.

The cost is two URLs and two projects to link.

**Training never runs on Vercel.** It needs pandas and pandera (the `[train]` extra), takes
~30 s of CPU, and must pass the metric gate. You run it locally against the production
database and Blob store; the function only serves.

## Limits this is designed around (Hobby, from Vercel's docs)

| Limit | Value | What ModelHub does |
|---|---|---|
| Python versions | 3.12 (default), 3.13, 3.14 | `.python-version` = 3.14 and `requires-python = ">=3.14,<3.15"` |
| Python bundle | 500 MB uncompressed | pandas moved to a `[train]` extra. Measured Linux (manylinux, cp314) install of the runtime deps: **352 MB without pandas** (436 MB with). `excludeFiles` drops web/, tests/, data/, docs/, migrations etc. |
| Duration | 300 s max | `maxDuration: 60`. Predictions take milliseconds; the cron job runs in seconds |
| Memory | 2 GB / 1 vCPU | both models together are a few MB in memory |
| Request body | 4.5 MB | batch endpoint capped at 256 items, far below |
| Cron | once a day, ±59 min; GET with `Authorization: Bearer $CRON_SECRET`; no retries | `/cron/daily` at `17 5 * * *`: drift for every production model, log retention, stale rate-limit buckets |
| Blob (free) | 1 GB storage, 10k simple / 2k advanced ops, 10 GB transfer per month | two artifacts ≈ 5 MB; each cold instance reads each artifact once, then serves it from `/tmp` |

The docs don't say whether pyproject extras are installed, so the serving dependencies are
the plain `[project] dependencies` and nothing on the serving path needs an extra.

## How serving works on Vercel

- **Startup is lazy.** The first request on a new instance creates keys (insert-if-absent)
  and is answered straight away. Models are not loaded at startup: each one is downloaded,
  verified and loaded on its first prediction, or ahead of it by `POST /warm`, which the
  web app sends in the background as soon as a visitor arrives. scikit-learn is imported
  at that point too, not when the app module is. Nothing relies on ASGI lifespan events or
  background threads (`MODELHUB_SERVERLESS=true`).
- **The web app's registry pages don't call the API per request.** The catalog, model
  pages and both prediction forms are prerendered and refreshed in the background every
  5 minutes; a failed refresh keeps the last good page. `next build` on Vercel reads the
  registry through `MODELHUB_API_URL`, so the API project should be deployed first. If the
  API can't be reached during a build, the pages are built with a placeholder and fill in
  on their first refresh.
- **Artifacts** are read from a *private* Blob store under content-addressed pathnames
  (`modelhub/sha256/<digest>/model.skops`). Every read is checked against the SHA-256 in the
  registry before skops deserializes it, and the verified bytes are cached under `/tmp`.
  - Blob rather than bundling: the registry is the source of truth, so promote/rollback must
    work without a redeploy. Bundling artifacts would tie model versions to deployments, and
    the build would have to train (it must not).
- **Database:** Neon's pooled URL with SQLAlchemy `NullPool`, so a frozen instance holds no
  connections. Connect timeout is 3 s. Already-resolved aliases and already-verified keys
  keep working while the database is unreachable.
- **Rate limits** live in Postgres (`rate_limit_buckets`), so they hold across instances.
  - Every key has a bucket.
  - The web app's key (`MODELHUB_TRUSTED_PROXY_KEYS`, default `web`) also gets one bucket per
    visitor IP. The IP comes from Vercel's `x-real-ip` and is forwarded in
    `X-ModelHub-Client-IP`. The API trusts that header only from that key and stores only an
    HMAC of the IP.
  - If the bucket store errors, the check fails open, and that is counted.
- **Prediction logs** are written inside the request (best-effort; failures are counted, not
  surfaced). There is no background queue on Vercel.
- **Monitoring:**
  - `/monitoring/summary` and `/models/{name}/drift` read from Postgres, so they are correct
    across instances. The web app's monitoring page uses them.
  - **`/metrics` (Prometheus) is per instance on Vercel.** Each function instance has its own
    counters, they reset when the instance is recycled, and nothing scrapes them. It stays
    for the Docker/Fly path (Prometheus + Grafana in `docker-compose.yml`).
  - On Vercel, treat `/metrics` as a debugging aid, not monitoring. Aggregated metrics would
    need a push model (OTLP to a hosted backend via `MODELHUB_OTEL_EXPORTER_OTLP_ENDPOINT`
    for traces, or a metrics exporter), which isn't configured here.

## What you need

- A Vercel account (Hobby).
- Neon Postgres via the Vercel Marketplace (free tier), attached to the **API** project.
- A **private** Vercel Blob store, attached to the **API** project.
- Random secrets:
  - key pepper: `openssl rand -hex 32`
  - web key: `"web_$(openssl rand -hex 24)"`
  - admin key: `"ops_$(openssl rand -hex 24)"`
  - cron secret: `openssl rand -hex 32`
  - metrics token (optional): `openssl rand -hex 32`
- Locally: Python 3.14 and this repo installed with the training extra:
  `python3.14 -m venv .venv && .venv/bin/pip install -c requirements.lock -e ".[train]"`.

## Step by step

### 1. API project (`modelhub-api`, root directory = repo root)

```bash
npm i -g vercel@latest && vercel login
cd <repo root>
vercel link --project modelhub-api
# Storage tab (or `vercel integration add neon`): add Neon Postgres -> injects DATABASE_URL,
#   DATABASE_URL_UNPOOLED, ... into the project.
# Storage tab: create a Blob store with access "private", connect it to this project
#   -> injects BLOB_READ_WRITE_TOKEN (and/or BLOB_STORE_ID).
```

Environment variables for the API project (Production, plus Preview if you deploy previews):

| Variable | Value | Notes |
|---|---|---|
| `DATABASE_URL` | injected by Neon | pooled (`-pooler` host). `postgres://` is normalised to psycopg; `sslmode` kept |
| `DATABASE_URL_UNPOOLED` | injected by Neon | not used by the function; used by your local migrations/training |
| `BLOB_READ_WRITE_TOKEN` / `BLOB_STORE_ID` | injected by Blob | read by the `vercel-blob` SDK |
| `MODELHUB_ENV` | `prod` | refuses the dev pepper, `dev-*` keys and `auth_disabled` |
| `MODELHUB_SERVERLESS` | `true` | lazy startup, inline logging, no threads |
| `MODELHUB_DB_NULL_POOL` | `true` | Neon's pooler pools |
| `MODELHUB_AUTO_CREATE_SCHEMA` | `false` | Alembic owns the schema |
| `MODELHUB_STORAGE_BACKEND` | `vercel_blob` | |
| `MODELHUB_RATE_LIMIT_BACKEND` | `database` | in-process limits don't work across instances |
| `MODELHUB_KEY_PEPPER` | `openssl rand -hex 32` | mark Sensitive. Must never change after keys exist |
| `MODELHUB_BOOTSTRAP_API_KEYS` | `web:<web key>:predict,ops:<admin key>:admin` | inserted once if absent; rotate later with the CLI |
| `CRON_SECRET` | random | Vercel Cron sends it as `Authorization: Bearer …` |
| `MODELHUB_METRICS_TOKEN` | random (optional) | for `/metrics`; see the note above |
| `MODELHUB_CORS_ORIGINS` | `[]` | the browser never calls the API |
| `MODELHUB_RATE_LIMIT_PER_MINUTE` / `_BURST` | e.g. `600` / `60` | applies to the `web` key as a whole (all visitors together) |
| `MODELHUB_CLIENT_RATE_LIMIT_PER_MINUTE` / `_BURST` | `20` / `10` (defaults) | per visitor IP |
| `MODELHUB_LOG_RETENTION_DAYS` | `30` (default) | applied by the daily cron |

```bash
vercel env add MODELHUB_ENV production      # repeat for each variable above
```

### 2. Migrate Neon and publish the models (from your machine)

```bash
vercel env pull .env.vercel --environment=production    # never commit this file
set -a; . ./.env.vercel; set +a
export MODELHUB_DATABASE_URL="$DATABASE_URL_UNPOOLED"    # DDL + training over a direct connection
export MODELHUB_STORAGE_BACKEND=vercel_blob MODELHUB_AUTO_CREATE_SCHEMA=false
# If .env.vercel has no BLOB_READ_WRITE_TOKEN (OIDC-only store), copy the store's
# read-write token from the Storage tab:  export BLOB_READ_WRITE_TOKEN=...

.venv/bin/modelhub db upgrade      # alembic upgrade head (prints host only, never credentials)
.venv/bin/modelhub db check        # "No new upgrade operations detected."
.venv/bin/modelhub train configs/car_price.yaml configs/school_recommender.yaml \
    --register --alias production  # trains, enforces the metric gate, uploads to Blob, registers
.venv/bin/modelhub list
```

Later model updates use the same `train … --register --alias staging`, then
`modelhub promote <model> <version>` (or the admin API). The function sees alias moves
within 5 s, with no redeploy.

### 3. Deploy the API

```bash
vercel deploy --prod
curl https://<api>.vercel.app/readyz      # {"status":"ok", "models_loaded":[...]} (first call loads models)
```

### 4. Web project (`modelhub-web`, root directory = `web/`)

```bash
cd web
vercel link --project modelhub-web
vercel env add MODELHUB_API_URL production       # https://<api>.vercel.app
vercel env add MODELHUB_API_KEY production       # the <web key> from MODELHUB_BOOTSTRAP_API_KEYS
vercel env add MODELHUB_API_DOCS_URL production  # optional: https://<api>.vercel.app
vercel deploy --prod
```

There are no `NEXT_PUBLIC_*` variables. The key is only read by server components and two
route handlers: `/api/predict/[model]`, which forwards nothing but predictions for the two
models on their `production` alias, and `/api/warm`, which forwards the warm-up call (no
input, no output, at most one per 30 s per instance).

### 5. After deploying

- `vercel logs` on the API: look for `modelhub api ready; loaded=[]` on the first request
  (an empty list is expected: models load on first use), then `loaded car-price v…` after
  the first warm-up or prediction.
- Cron runs once a day. To trigger it by hand:
  `curl -H "Authorization: Bearer $CRON_SECRET" https://<api>.vercel.app/cron/daily`.
- Rotate the web key:
  1. `modelhub create-key web --role predict` (locally, same env as step 2, plus
     `MODELHUB_KEY_PEPPER` exported).
  2. Update `MODELHUB_API_KEY` in the web project and redeploy it. The old key stops working
     within 30 s.

## Known gaps

- Cold start of a registry read = Python imports without scikit-learn (0.45 s locally) +
  Neon wake-up (sub-second according to Neon; not verified here). The first prediction or
  warm-up on a new instance adds the scikit-learn import (about 1 s locally) and the
  download of the artifact from Blob. Only the total before the lazy start has been
  measured on Vercel (11.3 s for a first visit, one sample).
- After a promote or rollback, the prerendered web pages can show the previous version's
  metrics and form choices for up to 5 minutes. Predictions use the current alias.
- Per-visitor limits key on the IP Vercel reports. Visitors behind one NAT share a bucket.
- Rate limiting costs one database round trip per prediction, and fails open if Neon is
  unreachable.
- `/metrics` doesn't aggregate on Vercel (see above). There is no alerting.
- Drift needs ≥200 logged requests per feature before it scores anything; a demo with little
  traffic will mostly report "not enough samples".
- Retention depends on the daily cron (±59 min, no retries).

## Local simulation (what was actually run)

| Real deployment | Local stand-in |
|---|---|
| Neon | PostgreSQL 18.7 started from a scratch data directory, given `postgres://…` URLs like Neon's |
| Python function | uvicorn with `--lifespan off`, run from a venv with **only** the serving dependencies (no pandas or pandera), and the production-style env above (`MODELHUB_ENV=prod`, serverless, NullPool, DB rate limits) |
| Blob | the local artifact store. The Blob backend itself is covered by tests with a fake SDK client, including an end-to-end train → upload → serve test |
| Web project | `next start` on the production build, with only `MODELHUB_API_URL` and `MODELHUB_API_KEY` set |

Steps run: `modelhub db upgrade`, `db check`, `train --register --alias production`, then
predictions for both models through the web proxy, the monitoring page, per-visitor 429s,
cron and admin auth. Results are in the README's "Measured locally" section.
