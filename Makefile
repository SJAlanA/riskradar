# Risk Radar make targets. Owner: Shruti (MLOps/DevOps).
# One `# --- <name> ---` block per owner; add your own targets inside your block.
# Everything here runs offline unless the target name says "online".

PYTHON ?= python
# Eval areas run in parallel by `make metrics` / `make reproduce` (JOBS=1: one process, as before).
JOBS ?= 4
SEED ?= 7
export RISKRADAR_OFFLINE ?= 1

.PHONY: help data train test test-all lint format replay dashboard metrics backtest reproduce reproduce-online metrics-online clean

help:  ## List targets
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

# --- shruti ---

data:  ## Generate the synthetic delivery/inventory history (deterministic, seed $(SEED))
	$(PYTHON) data/generate_synthetic.py --seed $(SEED)

train: data  ## Train the disruption model and write models/ (model + model card)
	$(PYTHON) -m src.ml.train --seed $(SEED)

backtest: train  ## Walk-forward backtest, model vs baseline -> evals/results/devops_*.json, docs/metrics/mlops_devops.md
	$(PYTHON) -m evals.devops.backtest_eval

test: train  ## Offline test suite (excludes slow tests), as CI runs it
	$(PYTHON) -m pytest -m "not slow"

test-all: train  ## Every test, including the slow early-warning eval
	$(PYTHON) -m pytest

lint:  ## Ruff lint and format check, as CI runs it
	ruff check .
	ruff format --check .

format:  ## Apply ruff formatting
	ruff format .

replay: train  ## Full 60-day replay; HITL events wait in the queue
	$(PYTHON) run.py --replay --hitl-mode queue

dashboard:  ## Serve the dashboard on http://localhost:8000
	$(PYTHON) -m src.dashboard

metrics: train  ## Run every eval offline and compile docs/metrics.md
	$(PYTHON) -m evals.run_all --mode offline --jobs $(JOBS)

reproduce: train  ## Fresh clone -> data -> model -> all evals -> docs/metrics.md, offline
	$(PYTHON) -m evals.run_all --mode offline --jobs $(JOBS)

reproduce-online: train  ## Replay a cache you recorded with RISKRADAR_LLM_CACHE=record (none is committed)
	@ls data/llm_cache/*.json >/dev/null 2>&1 || { echo "No recorded cache in data/llm_cache/. Record one first: RISKRADAR_LLM_CACHE=record make metrics-online (needs your key)."; exit 1; }
	RISKRADAR_OFFLINE=0 RISKRADAR_LLM_CACHE=replay $(PYTHON) -m evals.run_all --mode replay --jobs $(JOBS)

metrics-online: train  ## Every eval with real Claude calls; needs ANTHROPIC_API_KEY in .env (costs money)
	RISKRADAR_OFFLINE=0 $(PYTHON) -m evals.run_all --mode online --jobs $(JOBS)

clean:  ## Remove generated data, models and run outputs (keeps committed eval results)
	rm -f data/synthetic/*.csv models/*.joblib
	rm -rf outputs data/state

# --- juee ---

# --- parth ---

# --- alan ---

# --- iris ---

# --- ishitha ---
