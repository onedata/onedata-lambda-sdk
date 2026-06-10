.PHONY: build publish lint format type-check clean

build:
	uv build

publish:
	uv publish

lint:
	uv run ruff check .

format:
	uv run ruff format .
	uv run ruff check --select I --fix .

type-check:
	uv run mypy onedata_lambda_utils

clean:
	rm -rf build dist *.egg-info
