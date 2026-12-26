.PHONY: install test lint format up down dashboard-install dashboard-build bench

install:
	python -m pip install -e ".[dev]"

test:
	pytest -q

lint:
	ruff check .
	ruff format --check .

format:
	ruff check --fix .
	ruff format .

up:
	docker compose up --build

down:
	docker compose down -v

dashboard-install:
	cd dashboard && npm install

dashboard-build:
	cd dashboard && npm run build

bench:
	python benchmarks/run_benchmarks.py
