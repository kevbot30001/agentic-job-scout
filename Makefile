.PHONY: check test contract-test build

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run pytest

test:
	uv run pytest

contract-test:
	uv run pytest tests/test_contract.py

build:
	docker buildx build --build-context sdk=../agentic-sdk -t agentic-job-scout:dev .
