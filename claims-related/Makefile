
install-dev-dependencies:
	uv sync --extra dev

lint-code:
	uvx ruff@0.15.17 check --select I --fix

format-code:
	uvx ruff@0.15.17 format

docker-rebuild:
	docker build -t single-source:latest -f Dockerfile .

docker-terminal:
	docker run -it --rm -v $(PWD)/data:/home/app/data single-source:latest ash

docker-run-csv-to-json:
	docker run -it --rm -v $(PWD)/data:/home/app/data single-source:latest ./.venv/bin/python -m single_source.format_json --input-path data/2025_Claims_SingleSource_V9.1.csv --output-path data/qpp-single-source-2025.json --overwrite

docker-test:
	docker run -it --rm -v $(PWD)/data:/home/app/data single-source:latest ./.venv/bin/python -m pytest tests/test_parse_single_source/test_parser.py
