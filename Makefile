.PHONY: run worker migrate seed test lint format audit ci

PYTHON ?= python3

run:
	$(PYTHON) app.py

worker:
	$(PYTHON) worker.py

migrate:
	$(PYTHON) -m migrations.runner

seed:
	$(PYTHON) seed.py

test:
	$(PYTHON) -m pytest -v --cov --cov-report=term-missing --cov-fail-under=67

lint:
	ruff check .
	black --check .
	mypy core/ services/ repositories/

audit:
	pip-audit -r requirements.txt

format:
	black .
	ruff check --fix .

ci: lint audit test
