.PHONY: install dev migrate seed test test-js lint format typecheck worker

install:
	pip install -r requirements-dev.txt

dev:
	uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

worker:
	python -m app.tasks.outbox_worker

migrate:
	alembic upgrade head

seed:
	python seed.py

test:
	pytest --cov=app --cov-report=term-missing --cov-fail-under=80

test-js:
	node --test tests/js/*.test.mjs

lint:
	ruff check app/ tests/ seed.py

format:
	black app/ tests/ seed.py

typecheck:
	mypy app/
