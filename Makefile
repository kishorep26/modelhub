.PHONY: install train test lint typecheck api web up audit k8s-lint k8s-up k8s-test k8s-down

PY ?= .venv/bin

install:            ## Python 3.14 venv + pinned deps, and web deps
	python3.14 -m venv .venv
	$(PY)/pip install -c requirements.lock -e ".[dev]"
	cd web && npm ci

train:              ## train both models, enforce the gate, register, point production at them
	$(PY)/modelhub train configs/car_price.yaml configs/school_recommender.yaml --register --alias production

test:
	$(PY)/pytest -q --cov=modelhub

lint:
	$(PY)/ruff check . && $(PY)/ruff format --check .
	cd web && npm run lint

typecheck:
	$(PY)/mypy
	cd web && npm run typecheck

api:                ## serve on :8000 (reads .env)
	$(PY)/uvicorn modelhub.serving.main:app --port 8000

web:                ## Next.js dev server on :3000 (reads web/.env.local)
	cd web && npm run dev

up:                 ## full stack in Docker: postgres, api, web, prometheus, grafana, jaeger
	docker compose up --build

audit:
	$(PY)/pip-audit -r requirements.lock --strict
	cd web && npm audit


# ---- Kubernetes (any cluster your kubectl context points at; see docs/kubernetes.md) ----
CHART ?= deploy/helm/modelhub
K8S_NS ?= modelhub
IMAGE_TAG ?= dev

k8s-lint:           ## static checks: chart lint, schema validation, Terraform validate
	helm lint $(CHART) -f $(CHART)/ci/demo-values.yaml --strict
	helm template mh $(CHART) -f $(CHART)/ci/demo-values.yaml --set networkPolicy.enabled=true \
	  --set ingress.enabled=true | kubeconform -strict -summary
	cd deploy/terraform && tofu fmt -check -diff && tofu init -backend=false -input=false && tofu validate

k8s-up:             ## build the image and install the whole stack (demo Postgres + object store)
	docker build -t modelhub-api:$(IMAGE_TAG) .
	helm upgrade --install mh $(CHART) -n $(K8S_NS) --create-namespace \
	  -f $(CHART)/ci/demo-values.yaml --set image.tag=$(IMAGE_TAG) \
	  --set config.rateLimitPerMinute=10000000 --set config.rateLimitBurst=100000 \
	  --wait --timeout 10m

k8s-test:           ## helm test, then restart every API pod under load (must drop nothing)
	helm -n $(K8S_NS) test mh
	NAMESPACE=$(K8S_NS) IMAGE=modelhub-api:$(IMAGE_TAG) scripts/k8s_rollout_check.sh

k8s-down:
	helm -n $(K8S_NS) uninstall mh --wait
	kubectl delete namespace $(K8S_NS)
