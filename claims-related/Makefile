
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
	docker run -it --rm -v $(PWD)/data:/home/app/data single-source:latest ./.venv/bin/python -m single_source.format_json --input-path data/2026_Claims_Single_Source.csv --output-path data/qpp-single-source-2026.json --overwrite

docker-compare-json:
	docker run -it --rm -v $(PWD)/data:/home/app/data single-source:latest ./.venv/bin/python -m single_source.compare --json-1 data/qpp-single-source-2025.json --json-2 data/qpp-single-source-2026.json --output-path data/compare-25-26.html --overwrite

docker-test:
	docker run -it --rm -v $(PWD)/data:/home/app/data single-source:latest ./.venv/bin/python -m pytest tests/test_parse_single_source/test_parser.py

launch-jupyter:
	uv run --with jupyter jupyter lab
