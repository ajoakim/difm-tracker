PY ?= .venv/bin/python
DIFM_DB ?= data/tracker.db

.PHONY: help venv test poll serve backup resolve backfill rollup up down logs health clean

help:
	@grep -E '^[a-z-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

venv: ## Create the virtualenv and install dependencies
	python3 -m venv .venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -r requirements.txt pytest

test: ## Run the test suite
	$(PY) -m pytest -q

poll: ## Run the poller in the foreground
	DIFM_DB=$(DIFM_DB) $(PY) -m tracker.poller

serve: ## Run the web app on :8080
	DIFM_DB=$(DIFM_DB) $(PY) -m uvicorn tracker.app:app --host 0.0.0.0 --port 8080

backup: ## Snapshot the database via SQLite's online backup API
	DIFM_DB=$(DIFM_DB) $(PY) -m tracker.backup

resolve: ## Match tracks to YouTube Music in bulk (LIMIT=200, STARRED=1)
	DIFM_DB=$(DIFM_DB) $(PY) -m tracker.resolve \
	  --limit $${LIMIT:-200} $${STARRED:+--starred}

backfill: ## Recover tracks the poller missed (one request per channel)
	DIFM_DB=$(DIFM_DB) $(PY) -m tracker.backfill

rollup: ## Fold play rows older than DIFM_RETAIN_DAYS into daily buckets
	DIFM_DB=$(DIFM_DB) $(PY) -m tracker.retention

up: ## Start the stack
	docker compose up -d --build

down: ## Stop the stack. The ./data bind mount is untouched.
	docker compose down

logs: ## Tail both containers
	docker compose logs -f

health: ## Ask the web container whether the poller is still alive
	@curl -fsS localhost:8080/healthz && echo || \
	  (echo "unhealthy (or not running)"; exit 1)

clean: ## Remove caches. Never touches data/.
	rm -rf .pytest_cache **/__pycache__ tracker/__pycache__ tests/__pycache__
