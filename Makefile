SHELL := /bin/bash
PYTHON ?= python3
CONTAINER ?= podman
IMAGE ?= localhost/test-manager
TAG ?= 0.5.4
DEPS := $(CURDIR)/.deps
export PYTHONPATH := $(CURDIR)/backend$(if $(wildcard $(DEPS)),:$(DEPS))

.PHONY: help install install-dev test run dev check catalog docker-build deploy undeploy

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Install runtime dependencies
	$(PYTHON) -m pip install -r backend/requirements.txt

install-dev: ## Install runtime + test dependencies
	$(PYTHON) -m pip install -r backend/requirements-dev.txt

test: ## Run the backend test suite (no cluster needed)
	cd backend && $(PYTHON) -m pytest tests -q

check: ## Byte-compile the backend
	$(PYTHON) -m compileall -q backend/app

catalog: ## Rebuild case catalog + complexity scores from AGENT_TEST_ROOT datasets
	$(PYTHON) tools/build_catalog.py

run: ## Run the API + UI on :8080
	cd backend && $(PYTHON) -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8080

dev: ## Run with auto-reload
	cd backend && $(PYTHON) -m uvicorn app.main:create_app --factory --reload --host 0.0.0.0 --port 8080

docker-build: ## Build the container image (CONTAINER/IMAGE/TAG overridable)
	$(CONTAINER) build -t $(IMAGE):$(TAG) .

deploy: ## Apply Kubernetes manifests (excluding *.yaml.example)
	kubectl apply -f deploy/

undeploy: ## Delete the namespace and everything in it
	kubectl delete -f deploy/ --ignore-not-found
