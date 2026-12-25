# Makefile for HoardCore - Research Toolkit for AI Agents
# Usage:
#   make install              - Lightweight editable install ([pdf,docx,epub,test]); OCR optional
#   make run                  - Scrape a sample URL (https://example.com)
#   make discover QUERY="..." - Live web search + ingest top results
#   make test                 - Run the full pytest suite
#   make clean                - Remove cached data, vault, and Python caches
#
# Set PYTHON to override the interpreter (defaults to python3.11).

.PHONY: install run discover test bench clean lint audit typecheck coverage check version cc-regressions

PYTHON ?= python3.11
QUERY ?=

install:
	@echo "🔧 Installing HoardCore into a virtualenv..."
	@test -d venv || $(PYTHON) -m venv venv
	venv/bin/python -m pip install --upgrade pip
	venv/bin/python -m pip install -e ".[pdf,docx,epub,test]"
	@echo "For OCR of scanned PDFs, install the optional fallback next:"
	@echo "  venv/bin/python -m pip install rapidocr_onnxruntime"
	@echo "✅ Lightweight install complete. Dense retrieval (ONNX, no torch) is on by default."

run:
	@echo "🚀 Testing HoardCore on a sample URL..."
	venv/bin/python hoardcore.py scrape https://example.com

discover:
	@test -n "$(QUERY)" || { echo 'Usage: make discover QUERY="<search terms>"'; exit 1; }
	@echo "🔎 Searching the web and ingesting top results..."
	venv/bin/python hoardcore.py discover --query "$(QUERY)"

test:
	@echo "🧪 Running HoardCore test suite (pytest)..."
	venv/bin/python -m pytest tests/ -q

lint:
	@echo "🧼 Ruff lint..."
	venv/bin/python -m ruff check hoardcore.py tests/

audit:
	@echo "🔐 Bandit security scan..."
	venv/bin/python -m bandit -q hoardcore.py

typecheck:
	@echo "🛡️ Pyright type check..."
	venv/bin/python -m pyright hoardcore.py --pythonpath venv/bin/python

coverage:
	@echo "📊 Coverage report (fail under 77%)..."
	venv/bin/python -m pytest tests/ -q --cov=hoardcore --cov-report=term-missing --cov-fail-under=77

version:
	@echo "🔖 Version/changelog sync (same gate CI runs)..."
	venv/bin/python tools/check_version.py

# `make check` runs the same gate types as CI (ci.yml) on a single interpreter
# with editable extras: lint, bandit, pyright, coverage floor, version sync,
# and the bench perf ceiling.
check: lint audit typecheck coverage version cc-regressions bench
	@echo "✅ All gates green."

cc-regressions:
	@echo "🧪 Checking CC1–CC13 regression mappings..."
	venv/bin/python tools/check_cc_regressions.py

bench:
	@echo "📐 Running vector-search benchmark (float32 vs int8 x page size)..."
	venv/bin/python tools/bench_vector.py --vectors 20000 --max-ms 500

clean:
	@echo "🧹 Cleaning up HoardCore data..."
	rm -rf hoardcore_data/
	rm -rf __pycache__/
	rm -rf .pytest_cache/
	rm -rf .ruff_cache/
	@echo "✅ Clean complete. (hoardcore.toml is kept — delete it by hand if you want a pristine config.)"