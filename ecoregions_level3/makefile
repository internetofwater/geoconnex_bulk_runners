IMAGE ?= ecoregions_level3_bulk_rdf

deps:
	uv sync

test:
	uv run pytest

run:
	uv run src/template.py

build:
	docker build -t $(IMAGE) .

run_container:
	docker run --rm $(IMAGE)
