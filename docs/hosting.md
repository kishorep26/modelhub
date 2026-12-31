# Hosting options

> **Deployed: the free Vercel path in [deploy.md](deploy.md)** (Next.js + Python
> Function on Vercel, Neon Postgres, Vercel Blob), live since 2026-11-28. This page
> compares the options and documents the always-on Fly.io alternative, which is configured
> (`deploy/fly.toml`, `Dockerfile`) but not deployed, for anyone who wants
> Prometheus/Grafana and zero cold starts for a few dollars a month.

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
| **Vercel Functions + Neon + Blob (free, now the chosen demo path: [deploy.md](deploy.md))** | pages are prerendered, so they don't wait on it; a cold instance answers registry reads after a 0.45 s import (locally), and imports scikit-learn and fetches an artifact from Blob on the first prediction or background warm-up. One first visit measured on Vercel before that change: 11.3 s | free tier | per-instance state is the catch: rate limits moved to Postgres, startup made lazy, logs written inline, `/metrics` doesn't aggregate. The earlier `render-to-vercel/` port broke on sklearn-version-pinned pickles; skops + version fingerprints address that |
| Export models to ONNX and run in the browser/edge | none | free | removes the platform this project is about (registry, logging, auth); the KNN recommender also needs the catalogue |
| Vercel (web) + Fly.io API with one always-on machine + managed Postgres | none for the API | a small monthly cost for one shared-cpu 512 MB machine and a 1 GB volume (check fly.io/pricing) | the paid alternative, documented below |

## Fly.io alternative (always-on)

```mermaid
flowchart LR
  U[Browser] -->|HTTPS| V[Vercel: Next.js web]
  V -->|server-side fetch + X-API-Key| F[Fly.io: modelhub-api, min_machines_running = 1]
  F --> P[(Managed Postgres: registry, keys, prediction logs)]
  F --> A[(Fly volume /data: skops artifacts)]
```

* **API on Fly.io**, `deploy/fly.toml`: `min_machines_running = 1` and `auto_stop_machines = "off"`,
  so one machine is always warm. Models for the `production` alias are loaded at startup
  (measured locally: 2.9 s from process start to `/readyz` = 200 with both models loaded),
  and Fly's health check targets `/readyz`, so traffic only arrives after that.
  `/readyz` returns 503 only until startup completes. A database outage is reported as
  `"status": "degraded"` with 200, so the only machine isn't pulled from rotation while
  it can still serve from cache.
  - Cheaper middle ground (not tested): `auto_stop_machines = "suspend"` lets Fly snapshot
    the VM, and Fly documents resume times in the hundreds of milliseconds instead of a full boot.
* **First boot / lost volume:** `deploy/start.sh` starts as root only to `chown` the
  root-owned Fly volume at `/data`, then drops to uid 10001 with `setpriv` (not verified
  on Fly). It then runs `modelhub bootstrap`, which trains and registers a model only if
  its `production` version is missing or not loadable. A failed run or gate is logged and
  the API starts anyway, so the machine doesn't crash-loop. Normal restarts skip training.
* **Postgres:** any managed Postgres works through `MODELHUB_DATABASE_URL` (Fly Postgres, Neon,
  Supabase). What the API needs Postgres for on the request path, and what happens
  when the database is slow or unreachable:
  - alias → version: cached 5 s. On a DB error, the last known mapping keeps serving
    (`modelhub_stale_alias_total`).
  - API keys: cached 30 s. On a DB error, previously verified keys keep working
    (`modelhub_stale_auth_total`) and unknown keys get 503.
  - models: in memory after the first load.
  - prediction logs: written by a background thread from a bounded queue, so they are
    off the request path; rows are dropped and counted when the queue is full.
  - Connections time out after 3 s, and pool checkout after 5 s.

  I have not measured a scale-to-zero provider (e.g. Neon's free tier). When its compute
  is suspended, any request that misses these caches waits for the wake-up. That includes
  the first request after more than 5 s without traffic, because the alias cache will
  have expired. An always-on Postgres avoids that.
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

## Known gaps

* Every web visitor shares the `web` API key's rate-limit bucket. Per-client limiting
  would go at the edge (Vercel firewall) or in `web/app/api/predict/[model]/route.ts`.
* The rate limiter is in-process, so N replicas allow N× the configured rate. A Redis token
  bucket would fix that.
* Artifacts live on a per-machine volume. More than one machine needs object storage
  (S3/R2/Tigris) behind the `ArtifactStore` interface in `src/modelhub/storage.py`, which only
  has a local-filesystem implementation today.
