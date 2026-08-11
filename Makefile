# Thin wrappers over the CLI. The CLI is the product; make is a convenience.
FACTOR ?= ai_screen_work
UV ?= uv

.PHONY: sync lint typecheck test check ingest score publish backtest pipeline clean

sync:
	$(UV) sync

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

typecheck:
	$(UV) run mypy

test:
	$(UV) run pytest -q

check: lint typecheck test

ingest:
	$(UV) run dvi ingest --factor $(FACTOR)

score:
	$(UV) run dvi score --factor $(FACTOR)

publish:
	$(UV) run dvi publish --factor $(FACTOR)

backtest:
	$(UV) run dvi backtest --factor $(FACTOR)

pipeline: ingest score publish

clean:
	rm -rf data/interim data/processed data/cache
