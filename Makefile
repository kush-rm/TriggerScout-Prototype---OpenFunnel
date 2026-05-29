.PHONY: install demo test lint fmt check clean

# ── Install ────────────────────────────────────────────────────────────────────
install:
	python -m venv .venv
	.venv/bin/pip install -e ".[dev]"
	@echo "\n✓  Run: source .venv/bin/activate"

# ── Demo (sample data only — no live API calls to external sources) ────────────
demo:
	@if [ ! -f .env ]; then echo "ERROR: .env not found. Copy .env.example → .env and add your key."; exit 1; fi
	.venv/bin/python -m triggerscout.cli run --source sample --limit 10

# ── Dashboard ─────────────────────────────────────────────────────────────────
dashboard:
	.venv/bin/streamlit run dashboard/app.py

# ── Eval ──────────────────────────────────────────────────────────────────────
eval:
	.venv/bin/python eval/run_eval.py

# ── Tests (no live API) ───────────────────────────────────────────────────────
test:
	.venv/bin/pytest -v

# ── Lint ──────────────────────────────────────────────────────────────────────
lint:
	.venv/bin/ruff check src tests eval dashboard

fmt:
	.venv/bin/ruff format src tests eval dashboard

check: lint test

# ── Clean ─────────────────────────────────────────────────────────────────────
clean:
	rm -rf .venv __pycache__ .pytest_cache .ruff_cache dist *.egg-info
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
