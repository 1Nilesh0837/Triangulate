UV ?= uv
VENV := .venv
PYTHON := $(VENV)/bin/python
TRIANGULATE := $(VENV)/bin/triangulate

ifeq ($(OS),Windows_NT)
	PYTHON := $(VENV)/Scripts/python.exe
	TRIANGULATE := $(VENV)/Scripts/triangulate.exe
endif

.PHONY: setup lint typecheck test check demo clean docker-build

setup:
	$(UV) venv --python 3.12 --allow-existing $(VENV)
	$(UV) pip install --python $(PYTHON) -e ".[dev]"
	$(TRIANGULATE) --help > /dev/null

lint:
	$(PYTHON) -m ruff check src adapters tests

typecheck:
	$(PYTHON) -m mypy src adapters tests

test:
	$(PYTHON) -m pytest

check: lint typecheck test

demo:
	$(TRIANGULATE) run --repo click --commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 --tasks 5
	$(TRIANGULATE) report

clean:
	$(TRIANGULATE) clean

docker-build:
	docker build -t triangulate:latest .
