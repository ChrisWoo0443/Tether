.PHONY: install test lint format up down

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
