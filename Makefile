.PHONY: install lint format test coverage check clean

install:
	uv sync --extra dev

lint:
	uv run ruff check src tests
	uv run isort --check-only src tests
	uv run black --check src tests
	uv run lint-imports

format:
	uv run isort src tests
	uv run black src tests
	uv run ruff check --fix src tests

test:
	uv run pytest

coverage:
	uv run pytest --cov=wr --cov-report=term-missing --cov-fail-under=85

check: lint test

clean:
	rm -rf .pytest_cache .ruff_cache .coverage htmlcov dist build *.egg-info
