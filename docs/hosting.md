# Hosting plan (configured, not deployed)

## The problem

The two original apps run on Render's free tier, which spins a service down after a period
of inactivity. The next visitor waits 30–60 s while the container boots, installs nothing
new, and unpickles models. For a portfolio demo, that is usually the only request a
recruiter makes.

## Options considered

| Option | Cold start | Cost | Notes |
|---|---|---|---|
| Render free (status quo) | 30–60 s after idle | free | the problem we are solving |
| Render free + external "keep-alive" pinger | none, mostly | free | works against the spirit of the free tier; pings can lapse; not chosen |
| Serverless Python (Vercel/Lambda) | each cold instance re-imports scikit-learn/pandas and reloads artifacts (not measured here) | free tier | tried earlier in `render-to-vercel/`; in-memory state (rate limiter, model cache) also resets on every cold start, and the earlier port needed sklearn-version-pinned pickles |
| Export models to ONNX and run in the browser/edge | none | free | removes the platform this project is about (registry, logging, auth); the KNN recommender also needs the catalogue |
| **Vercel (web) + Fly.io API with one always-on machine + managed Postgres** | **none for the API** | a small monthly cost for one shared-cpu 512 MB machine and a 1 GB volume (check fly.io/pricing) | **chosen** |

## Chosen setup

```mermaid
flowchart LR
  U[Browser] -->|HTTPS| V[Vercel: Next.js web]
  V -->|server-side fetch + X-API-Key| F[Fly.io: modelhub-api, min_machines_running = 1]
  F --> P[(Managed Postgres: registry, keys, prediction logs)]
  F --> A[(Fly volume /data: skops artifacts)]
```

* **API on Fly.io**, `deploy/fly.toml`: `min_machines_running = 1` and `auto_stop_machines = "off"`,
  so one machine is always warm. Models for the `production` alias are loaded at startup
  (measured locally: 2.6 s from process start to `/readyz` = 200 with both models loaded),
  and Fly's health check targets `/readyz`, so traffic only arrives after that.
  - Cheaper middle ground (not tested): `auto_stop_machines = "suspend"` lets Fly snapshot
    the VM, and Fly documents resume times in the hundreds of milliseconds instead of a full boot.
* **First boot / lost volume:** `deploy/start.sh` runs `modelhub bootstrap`, which trains and
  registers a model only if its `production` version is missing or fails the SHA-256 check.
  Normal restarts skip training.
* **Postgres:** any managed Postgres works through `MODELHUB_DATABASE_URL` (Fly Postgres, Neon,
  Supabase). If it scales to zero (Neon free tier), the first query after idle is slower.
  The API limits the impact: alias→version lookups are cached for 5 s, and prediction
  logging runs after the response is sent.
* **Web on Vercel:** import the repo with root directory `web/`. Set `MODELHUB_API_URL`
  (the Fly URL) and `MODELHUB_API_KEY` (a `predict`-role key) as **server-side** env vars.
  The browser never sees the key, because predictions go through `app/api/predict/[model]`.
  If the API is unreachable, pages show an "API not reachable" card instead of crashing.

## Steps (when you decide to deploy)

```bash
# API
fly launch --no-deploy --copy-config -c deploy/fly.toml   # pick a unique app name
fly volumes create modelhub_artifacts --size 1 -r lax
fly secrets set MODELHUB_DATABASE_URL=postgresql+psycopg://... \
  MODELHUB_BOOTSTRAP_API_KEYS="web:$(openssl rand -hex 24):predict,ops:$(openssl rand -hex 24):admin"
fly deploy -c deploy/fly.toml
# Web: Vercel dashboard, root = web/, env MODELHUB_API_URL + MODELHUB_API_KEY
# Then set MODELHUB_CORS_ORIGINS in fly.toml to the Vercel domain.
```

## Known gaps for multi-replica deployments

* The rate limiter is in-process, so N replicas allow N× the configured rate. A Redis token
  bucket would fix that.
* Artifacts live on a per-machine volume. More than one machine needs object storage
  (S3/R2/Tigris) behind the `ArtifactStore` interface in `src/modelhub/storage.py`, which only
  has a local-filesystem implementation today.
