# ModelHub on Kubernetes

The Vercel demo is serverless. This is the other way to run ModelHub: as a normal
long-running service on a Kubernetes cluster, with a Helm chart
([deploy/helm/modelhub](../deploy/helm/modelhub)) and a Terraform module
([deploy/terraform](../deploy/terraform)) that installs it.

Everything on this page was run on a real cluster (Kubernetes v1.36.5, one node, on an
8 GB Apple M2 laptop). What was not run is listed under [Not verified](#not-verified).

## What gets deployed

```
                    Service (ClusterIP)                 HorizontalPodAutoscaler (CPU)
                           │                                      │ scales 2..5
                 ┌─────────┴──────────┐                           ▼
                 ▼                    ▼               Deployment: API pods (stateless)
            API pod              API pod   ...        init container: `modelhub db upgrade`
                 │                    │
        ┌────────┴────────────────────┴────────┐
        ▼                                      ▼
   Postgres                         S3-compatible bucket
   registry, aliases, API keys,     model artifacts, stored under
   rate-limit buckets, logs         their own SHA-256

   Job: bootstrap (train, gate, register, promote)      CronJob: drift check
```

- **The API is stateless.** Model artifacts live in an S3-compatible bucket
  (`S3ArtifactStore`), everything else in Postgres. A pod downloads each artifact once,
  checks its SHA-256 against the registry and caches it on local scratch space.
- **Rate limits hold across replicas**, because the token buckets are rows in Postgres
  (`MODELHUB_RATE_LIMIT_BACKEND=database`) and not counters in one process.
- **Training is a Job**, not part of API startup. It is idempotent: it trains only models
  that have no loadable production version, so it runs on every release and usually
  exits in seconds.
- **Postgres and the object store are bundled for demos only** (`postgres.enabled`,
  `objectStore.enabled`): one pod each, no replication, no backups. For anything real,
  point `database.url` and `s3.*` at managed services.

## Run it

Any cluster your `kubectl` context points at works (kind, k3d, OrbStack, minikube, a cloud
cluster). The autoscaler needs [metrics-server](https://github.com/kubernetes-sigs/metrics-server).

```bash
make k8s-lint                 # helm lint, schema validation, terraform validate
make k8s-up IMAGE_TAG=dev     # build the image, install API x2 + Postgres + object store
make k8s-test IMAGE_TAG=dev   # helm test, then restart every API pod under load
make k8s-down
```

On kind, load the image into the cluster first: `kind load docker-image modelhub-api:dev`.

Or with Terraform (also works with OpenTofu, which is what I used):

```bash
cd deploy/terraform
tofu init
tofu apply -var kube_context=orbstack -var image_tag=dev
tofu output -raw predict_api_key
```

The module creates the namespace with the `restricted` Pod Security Standard enforced,
generates every secret, stores them in one Kubernetes Secret that the chart reads
(`existingSecret`), and installs the chart. No secret value appears in Helm values or in
the release history.

## Design decisions

**Rollouts must not drop requests.** Three settings do this together:

1. `maxUnavailable: 0`, `maxSurge: 1`: a new pod must be Ready before an old one is
   removed, so capacity never drops.
2. Readiness is `/readyz`, which answers 503 until the models are loaded. A pod gets no
   traffic before it can answer a prediction.
3. A 5-second `preStop` sleep. When a pod is told to stop, Kubernetes removes it from the
   Service at the same moment, but that removal takes a moment to reach every node. The
   sleep keeps the pod serving while new connections stop arriving, and only then does it
   get SIGTERM and finish its in-flight requests.

The third one is easy to leave out, so I measured it both ways (below).

**Migrations run in an init container, in every pod.** This avoids Helm hook ordering
problems (a pre-install hook runs before the bundled Postgres exists; a post-install hook
with `--wait` deadlocks behind pods that cannot start without a schema). The cost is that
several pods start at once and all try to migrate. `modelhub db upgrade` therefore takes a
Postgres advisory lock: one process creates the schema, the others wait and then find
nothing to do. During a rolling upgrade old pods keep serving while new ones migrate, so
migrations must stay backward compatible (add first, remove in a later release). Set
`migrations.mode: none` to run them yourself.

**Pods run with as little privilege as possible.** Non-root (uid 10001), read-only root
filesystem with `emptyDir` scratch space, all capabilities dropped, the default seccomp
profile, and no service-account token (ModelHub never calls the Kubernetes API). The whole
release, including the bundled Postgres and object store, is admitted by a namespace that
enforces the `restricted` Pod Security Standard.

**No CPU limit on the API.** A CPU limit throttles a pod even when the node is idle, which
shows up directly as prediction latency. Memory has a limit, CPU has a request only.

**Scale down slowly.** The autoscaler adds pods as soon as CPU passes the target but waits
120 seconds before removing any, because every new pod has to load its models again.

## Measured

Cluster: Kubernetes v1.36.5 (OrbStack), one node, 8 GB Apple M2. Load comes from
[scripts/loadgen.py](../scripts/loadgen.py), running as a Job inside the cluster and
calling the prediction endpoint through the Service. It opens a new connection for every
request and sends on a fixed schedule, so a stalled pod cannot slow the test down and
hide its own failures.

| Check | Result |
|---|---|
| Restart every API pod under 30 requests/s for 75 s | **0 of 2,250 requests failed**, in each of 4 runs (9,000 requests). p50 9–11 ms, p99 42–137 ms. |
| The same, with the `preStop` sleep set to 0 | 71 and 90 of 2,250 failed (3.2% and 4.0%): connection refused and timeouts. |
| Autoscaling under 40 requests/s for 150 s | 2 → 5 replicas in about 40 s. 0 of 6,000 requests failed. p50 8.7 ms, p95 15.1 ms, p99 31.0 ms. Back to 2 replicas about 2 minutes after the load stopped. |
| `terraform apply` from an empty cluster | 21 s until the API pods were Ready (10 resources). A second `plan` reported no changes. `destroy` took 17 s. |
| Training Job on a new install | 37 s to train, gate, register and promote both models. |
| 6 processes running `db upgrade` at once on an empty Postgres | With the advisory lock: all 6 succeed, in 3 of 3 runs. With the lock disabled: 3 to 5 of the 6 crash with a unique-key violation, in 3 of 3 rounds. |
| Memory per API pod with both models loaded | about 230 MiB |

`make k8s-test` repeats the first check and fails if a single request fails. The CI
workflow has a job that does the same on a kind cluster. In its first run on GitHub,
2,250 of 2,250 requests succeeded during a full rollout (p50 7.1 ms, p99 383 ms).

## Not verified

- **One node only.** Spreading replicas across nodes and the PodDisruptionBudget during a
  node drain are configured but were not exercised.
- **NetworkPolicy** is off by default and was only rendered and schema-checked. The test
  cluster's network plugin does not enforce policies.
- **ServiceMonitor and Ingress** were rendered and schema-checked, not used: the cluster
  had no Prometheus Operator and no ingress controller. `/metrics` itself was checked on
  a running pod (401 without the token, metrics with it).
- **Real AWS S3 and IAM roles for service accounts** were not tried. The S3 store was
  tested against a fake client and a real S3-compatible server (Versity S3 Gateway).
- **No managed cluster** (EKS, GKE, AKS) was used. Nothing here costs money to run.
- The bundled Postgres and object store are single pods and lose nothing only as long as
  their volume survives.
