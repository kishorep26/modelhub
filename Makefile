.PHONY: install train test lint typecheck api web up audit

PY ?= .venv/bin

install:            ## Python 3.15 venv + pinned deps, and web deps
	python3.15 -m venv .venv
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
