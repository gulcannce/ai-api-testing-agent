.PHONY: install test lint format demo serve sample-report

install:
	pip install -e ".[all,dev]"

test:
	pytest --cov=apiagent --cov-report=term-missing

lint:
	ruff check .
	ruff format --check .

format:
	ruff format .
	ruff check --fix .

demo:
	apiagent demo --out reports/ || true

serve:
	uvicorn demo_api.main:app --port 8000

# Refreshes the sample report linked from the README
sample-report:
	apiagent demo --out docs/ || true
	mv docs/demo-report.md docs/sample-report.md
	mv docs/demo-report.json docs/sample-report.json
